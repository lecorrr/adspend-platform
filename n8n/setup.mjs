// Sets n8n up to post the app's alert notices to Telegram: the two credentials, then the
// workflow with the chat filled in, published. Runs in n8n's own image, before n8n starts, as the
// n8n-setup service of the compose file; running it again brings everything up to date.
//
// It reads the secrets from the environment and gives them to n8n's import command through a
// file only this user can read, deleted when it is done; n8n stores them encrypted.
//
// n8n 3 encrypts credentials with a data key that only its server makes, the first time it starts
// on a database; one-off commands such as the imports never make it. So on a new volume the
// credentials' import stops for want of that key, and n8n is started here once, where only this
// container reaches it, and stopped again before the import is tried a second time.

import { spawn, spawnSync } from "node:child_process";
import { chmodSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as pause } from "node:timers/promises";

const WORKFLOW_ID = "adspendAlerts001";
const JWT_CREDENTIAL = { id: "adspendAlertsJwt", name: "adspend: alert signing key" };
const TELEGRAM_CREDENTIAL = { id: "adspendTelegram1", name: "adspend: Telegram bot" };
const CHAT_PLACEHOLDER = "__TELEGRAM_CHAT_ID__";
const N8N = process.env.N8N_BIN || "n8n";
// What n8n's import says when the database has no data key yet.
const NO_DATA_KEY = "No active encryption key found";
// How much of n8n's output an error shows: the end, where n8n says what went wrong.
const OUTPUT_SHOWN = 2000;

class SetupError extends Error {}

class CommandFailed extends SetupError {
  constructor(args, reason, output) {
    super(`n8n ${args[0]} failed: ${reason}\n${output.trim().slice(-OUTPUT_SHOWN)}`);
    this.output = output;
  }
}

function setting(name, rule, explanation, fallback = "") {
  const value = (process.env[name] || fallback).trim();
  if (!rule.test(value)) {
    throw new SetupError(`${name} ${value ? "is not" : "is not set; it is"} ${explanation}`);
  }
  return value;
}

function settings() {
  return {
    botToken: setting(
      "TELEGRAM_BOT_TOKEN",
      /^\d+:[A-Za-z0-9_-]+$/,
      "the token BotFather gave the bot, such as 123456789:AA...",
    ),
    chatId: setting(
      "TELEGRAM_CHAT_ID",
      /^(-?\d+|@[A-Za-z0-9_]{5,})$/,
      "the chat's number (a group's is negative) or a channel's @name",
    ),
    baseUrl: setting(
      "TELEGRAM_BASE_URL",
      /^https?:\/\/[A-Za-z0-9.-]+(:\d+)?$/,
      "Telegram's address, https://api.telegram.org unless a test points it elsewhere",
    ),
    secret: setting(
      "ALERTS_SECRET",
      /^.{32,}$/,
      "the alerts' signing key the app has, at least 32 characters",
    ),
    // How long n8n's first start may take to be ready, and then to stop. The n8n service's
    // healthcheck gives it about three minutes; the tests shorten it.
    waitS: Number(
      setting(
        "N8N_SETUP_WAIT_S",
        /^[1-9]\d{0,3}$/,
        "a number of seconds from 1 to 9999, 180 unless set",
        "180",
      ),
    ),
  };
}

function credentials({ botToken, baseUrl, secret }) {
  return [
    {
      ...JWT_CREDENTIAL,
      type: "jwtAuth",
      data: { keyType: "passphrase", secret, algorithm: "HS256" },
    },
    {
      ...TELEGRAM_CREDENTIAL,
      type: "telegramApi",
      data: { accessToken: botToken, baseUrl },
    },
  ];
}

function workflow(chatId) {
  const file = new URL("./pacing-alerts.json", import.meta.url);
  const definition = JSON.parse(readFileSync(file, "utf8"));
  const telegram = definition.nodes.filter((node) => node.type === "n8n-nodes-base.telegram");
  if (telegram.length !== 1 || telegram[0].parameters.chatId !== CHAT_PLACEHOLDER) {
    throw new SetupError("pacing-alerts.json has no Telegram node waiting for its chat");
  }
  telegram[0].parameters.chatId = chatId;
  return definition;
}

function n8n(...args) {
  const run = spawnSync(N8N, args, { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
  const output = `${run.stdout || ""}${run.stderr || ""}`;
  if (run.error || run.status !== 0) {
    const reason = run.error ? run.error.message : `it exited with ${run.status}`;
    throw new CommandFailed(args, reason, output);
  }
  return output;
}

async function importCredentials(file, waitS) {
  try {
    n8n("import:credentials", `--input=${file}`);
  } catch (error) {
    if (!(error instanceof CommandFailed) || !error.output.includes(NO_DATA_KEY)) throw error;
    console.log("n8n setup: n8n has not run on this volume yet, so it starts once to make its key");
    await startOnce(waitS);
    console.log("n8n setup: n8n made its key and stopped");
    n8n("import:credentials", `--input=${file}`);
  }
}

// A port on this container's loopback address that nothing listens on.
function freeLoopbackPort() {
  return new Promise((resolve, reject) => {
    const probe = createServer();
    probe.once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

// Starts n8n's server where only this container reaches it, waits until it is ready, which n8n
// is only once its keys are made, and stops it again.
async function startOnce(waitS) {
  const port = await freeLoopbackPort();
  const url = `http://127.0.0.1:${port}/healthz/readiness`;
  const server = spawn(N8N, ["start"], {
    env: { ...process.env, N8N_LISTEN_ADDRESS: "127.0.0.1", N8N_PORT: String(port) },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  const keep = (chunk) => {
    output = (output + chunk).slice(-OUTPUT_SHOWN);
  };
  server.stdout.setEncoding("utf8").on("data", keep);
  server.stderr.setEncoding("utf8").on("data", keep);
  const ended = new Promise((resolve) => {
    server.once("error", (error) => resolve({ code: null, reason: error.message }));
    server.once("close", (code, signal) =>
      resolve({ code, reason: signal ? `it was stopped by ${signal}` : `it exited with ${code}` }),
    );
  });

  try {
    await untilReady(url, ended, waitS);
  } catch (error) {
    server.kill("SIGKILL");
    await ended;
    throw new SetupError(`${error.message}\n${output.trim()}`);
  }

  server.kill("SIGTERM");
  // The timer must not keep this process alive once n8n has stopped.
  const ending = await Promise.race([ended, pause(waitS * 1000, null, { ref: false })]);
  if (ending === null) {
    server.kill("SIGKILL");
    await ended;
    throw new SetupError(
      `n8n start did not stop within ${waitS} s of being asked to\n${output.trim()}`,
    );
  }
  if (ending.code !== 0) {
    throw new SetupError(`n8n start did not stop cleanly: ${ending.reason}\n${output.trim()}`);
  }
}

async function untilReady(url, ended, waitS) {
  const deadline = Date.now() + waitS * 1000;
  while (Date.now() < deadline) {
    const ending = await Promise.race([ended, pause(500, null, { ref: false })]);
    if (ending !== null) {
      throw new SetupError(`n8n start ended before it was ready: ${ending.reason}`);
    }
    if (await isReady(url)) return;
  }
  throw new SetupError(`n8n start was not ready at ${url} within ${waitS} s`);
}

async function isReady(url) {
  try {
    const answer = await fetch(url, { signal: AbortSignal.timeout(2000) });
    await answer.text();
    return answer.ok;
  } catch (error) {
    // Not listening yet, or too busy starting to answer in time.
    if (error instanceof TypeError || error.name === "TimeoutError") return false;
    throw error;
  }
}

async function main() {
  const values = settings();
  const folder = mkdtempSync(join(tmpdir(), "adspend-n8n-"));
  try {
    chmodSync(folder, 0o700);
    const credentialsFile = join(folder, "credentials.json");
    const workflowFile = join(folder, "workflow.json");
    writeFileSync(credentialsFile, JSON.stringify(credentials(values)), { mode: 0o600 });
    writeFileSync(workflowFile, JSON.stringify(workflow(values.chatId)), { mode: 0o600 });
    await importCredentials(credentialsFile, values.waitS);
    console.log("n8n setup: the signing key and the Telegram bot are stored");
    // An imported workflow is unpublished, so publishing it again is always allowed.
    n8n("import:workflow", `--input=${workflowFile}`);
    n8n("publish:workflow", `--id=${WORKFLOW_ID}`);
  } finally {
    rmSync(folder, { recursive: true, force: true });
  }
  if (!n8n("list:workflow", "--active=true", "--onlyId").includes(WORKFLOW_ID)) {
    throw new SetupError("the workflow was imported but is not published");
  }
  console.log(`n8n setup: the workflow is published; it posts to Telegram chat ${values.chatId}`);
}

try {
  await main();
} catch (error) {
  if (!(error instanceof SetupError)) throw error;
  console.error(`n8n setup: ${error.message}`);
  process.exit(1);
}
