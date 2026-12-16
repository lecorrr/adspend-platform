# The assistant

The assistant answers questions about the warehouse in Ukrainian or English: what a client
spent, who is off its budget's pace, which campaigns did best. Gemini reads the question and
calls read-only tools that an MCP server serves over the dbt models, then answers from what they
returned; a figure that is not in the tools' results is named under the answer.
[Decision record 7](../adr/0007-assistant-through-mcp-measured-by-evals.md) explains the design.
It runs from the command line, in the evals, and as a page of the app.

## A Gemini key

The assistant needs a key for the Gemini API from Google AI Studio. Its free tier costs nothing,
within limits per minute and per day for each project; the daily ones start again at midnight
Pacific time, about 10:00 in Kyiv. Google may use what the free tier is sent to improve its products,
which suits the synthetic data here, not real clients' data: for those, use a paid key, whose
prompts Google does not use, and nothing else changes.

1. Open [Google AI Studio's API keys](https://aistudio.google.com/apikey) and sign in.
2. Create a key in a project **without a billing account**, such as the one AI Studio makes for
   you, which keeps it on the free tier. A project with billing, like the one Terraform runs in,
   can put the key on the paid tier, which charges per token.
3. Copy the key. It goes into `.env` or Secret Manager below, and nowhere else: not into git,
   a chat or a ticket.

The model is `gemini-3.5-flash-lite` unless `ADSPEND_GEMINI__MODEL` says otherwise: of the
current models, it has the most requests a day on the free tier.

## On this machine

Put the key in `.env`:

```sh
ADSPEND_GEMINI__API_KEY=<the key>
```

Any warehouse will do, the demo's for instance (`make demo`). Then:

```sh
make ask Q="How much did Kvitka Flowers spend in November 2026?"
```

It prints the answer, the status, the model, how many model and tool calls it took, the time and
the tokens, and any figure it could not find in the tools' results. `uv run adspend ask
--trace "..."` also shows each tool call with its arguments. `make mcp` serves the same tools
over HTTP on `http://127.0.0.1:8090/mcp` for any MCP client, and `adspend mcp` without `--http`
serves them over stdio, as a desktop MCP client starts a server.

### The evals

The eval set is 53 questions in [evals/cases.toml](../../evals/cases.toml), each with what a
good answer does, checked by code: its status, its figures (SQL over the models, run when the
eval runs), the names and words it must have, and text it must avoid. They run on a warehouse of
their own, built through the real dbt models as of 4 December 2026, so every run sees the same
data:

```sh
make eval-data
```

```sh
make eval
```

`make eval` asks the 37 questions of the `dev` split, the ones to work on the assistant with;
`make eval SPLIT=test` asks the 16 held out for releases, never used for tuning, and
`SPLIT=all` both. `TRIALS=3` asks each question three times, which shows how often an answer
that passed once passes again. It prints the pass rate with its 95% interval and where the
report and the results are, under `data/eval/evals/`. The report gives the rate by category,
language and origin, what a question took, and every failure with its answer.

The run paces itself to 10 model calls a minute (`--per-minute`), below the free tier's limit
for the Flash-Lite models, and a question takes a few, so the `dev` split can take a quarter of
an hour. When a daily quota runs out, the run stops, keeps what it has, and prints the command
that carries on with the rest after midnight Pacific time.

### The app's page

The app reaches the tools over HTTP, as on Google Cloud. With the app running (`make db`, then
`make web`), start the MCP server in a second terminal:

```sh
make mcp
```

and give the app the same key in `.env`, then restart `make web`:

```sh
ADSPEND_WEB_GEMINI_API_KEY=<the key>
ADSPEND_WEB_ASSISTANT_MCP_URL=http://127.0.0.1:8090/mcp
```

The **Assistant** page is in the app's menu for every role. Each person sees their own
conversations; a follow-up such as "And in October?" reads the three answers before it.

## On Google Cloud

On Google Cloud the MCP server is a Cloud Run service of its own, `adspend-mcp`, running the
job's image. Its account may only read the analytics dataset; only the app's account may call it,
with an identity token; the app's account cannot read the warehouse. The key is a secret only
the app's account reads. This needs the app running first: [The app](google-cloud.md#8-the-app).

### The key's secret

If Terraform has not been applied since 0.6.0, apply it first. Expect it to add the server's
account, its two grants to read the analytics dataset and run queries, the deploy account's
right to act as it, and the key's secret, empty; and to change the app account's description.
Then give the key to Secret Manager without it reaching the shell's history. `read` waits for
you to paste it and press Enter, and shows nothing:

```sh
read -rs GEMINI_API_KEY
```

```sh
printf '%s' "$GEMINI_API_KEY" | gcloud secrets versions add adspend-gemini-api-key --data-file=-
```

```sh
unset GEMINI_API_KEY
```

The app reads the key at the version `infra/secrets.tf` names: add `"adspend-gemini-api-key" = 1`
there, in a pull request, for the key's first version.

### The server and the app's settings

Set `assistant = true` in `infra/terraform.tfvars`, then plan and apply as in
[step 5](google-cloud.md#5-apply). The plan adds 4: the service, the app's right to call it, the
deploy account's right to update it, and the app's right to read the key; and it changes the
app's service, which now has the server's address and the key. The app reads the key when it
starts, which is why the secret's value comes first. Until the next deploy the server runs
Google's sample page, and the assistant's questions fail with an error from the MCP server.

The deploy workflow needs the new variable, `GCP_MCP_SERVICE`:

```sh
terraform -chdir=infra output -raw github_variables | gh variable set --env-file - --repo lecorrr/adspend-platform
```

From now on a release builds the job's image with the MCP server in it, deploys the server, and
then migrates and deploys the app. To deploy the current release now:

```sh
gh workflow run deploy.yml --ref v0.6.0 --repo lecorrr/adspend-platform
```

The server answers only the app. To see that it runs, read its log:

```sh
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="adspend-mcp"' --freshness=1d --limit=20
```

## Limits and costs

| What | Limit | Where it is set |
| --- | --- | --- |
| Questions a day, per person | 30, from midnight in Kyiv | `ADSPEND_WEB_ASSISTANT_DAILY_QUESTIONS` |
| Questions a day, everyone together | 150, inside the free tier's requests a day | `ADSPEND_WEB_ASSISTANT_DAILY_TOTAL` |
| One question | 6 turns of the model, 12 tool calls, 150,000 input tokens, 40 seconds in the app | the loop's limits in code |
| One read of the warehouse | at most 100 MB billed; most bill BigQuery's minimum of 10 MB a table | `MAX_BYTES_BILLED` in code |

The MCP server scales to zero like the app, and its few seconds of CPU a question fall within
Cloud Run's free tier, which the services share. A question reads a few tables, each billed at
BigQuery's 10 MB minimum unless the same query ran in the last day: about 50 MB for a typical
question, so even 150 questions every day would use about a quarter of the free terabyte a
month. The key's secret is one more active version in Secret Manager.

## When it does not answer

| The page or the command says | What it means |
| --- | --- |
| The assistant is not set up here | The app has no key or no MCP server address; on Google Cloud, `assistant = true` and a deploy. |
| Gemini: the API key was refused | The key is wrong or was deleted; make a new one, and on Google Cloud add it as a new version of the secret. |
| Gemini: the daily quota is used up | The project's requests a day are spent; they start again at midnight Pacific time. |
| Gemini: too many requests | The minute's limit; the next question goes through. |
| the warehouse's MCP server: ... | The server cannot be reached or failed: `make mcp` is not running, or on Google Cloud read its log as above. |
| No answer: no reply after 6 turns of the model | The model kept calling tools; asking more narrowly helps. |
| Not found in what the tools returned: ... | A figure in the answer that the tools did not give, often the model's own arithmetic. Check it before using it. |
