// Sets n8n up to post the app's alert notices to Telegram: the two credentials, then the
// workflow with the chat filled in, published. Runs in n8n's own image, before n8n starts, as the
// n8n-setup service of the compose file; running it again brings everything up to date.
//
// It reads the secrets from the environment and gives them to n8n's import command through a
// file only this user can read, deleted when it is done; n8n stores them encrypted.

import { spawnSync } from "node:child_process";
import { chmodSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const WORKFLOW_ID = "adspendAlerts001";
const JWT_CREDENTIAL = { id: "adspendAlertsJwt", name: "adspend: alert signing key" };
const TELEGRAM_CREDENTIAL = { id: "adspendTelegram1", name: "adspend: Telegram bot" };
const CHAT_PLACEHOLDER = "__TELEGRAM_CHAT_ID__";
const N8N = process.env.N8N_BIN || "n8n";

class SetupError extends Error {}

function setting(name, rule, explanation) {
  const value = (process.env[name] || "").trim();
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
      "the chat's number (a group's starts with -100) or a channel's @name",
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
    throw new SetupError(`n8n ${args[0]} failed: ${reason}\n${output.trim().slice(-2000)}`);
  }
  return output;
}

function main() {
  const values = settings();
  const folder = mkdtempSync(join(tmpdir(), "adspend-n8n-"));
  try {
    chmodSync(folder, 0o700);
    const credentialsFile = join(folder, "credentials.json");
    const workflowFile = join(folder, "workflow.json");
    writeFileSync(credentialsFile, JSON.stringify(credentials(values)), { mode: 0o600 });
    writeFileSync(workflowFile, JSON.stringify(workflow(values.chatId)), { mode: 0o600 });
    n8n("import:credentials", `--input=${credentialsFile}`);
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
  main();
} catch (error) {
  if (!(error instanceof SetupError)) throw error;
  console.error(`n8n setup: ${error.message}`);
  process.exit(1);
}
