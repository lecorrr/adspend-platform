# 7. An assistant that reads the warehouse through MCP, measured by evals

Date: 2026-12-04. Status: accepted.

## Context

Account managers ask the same kinds of questions every week: how much a client spent last
month, who is over budget, which campaigns did best, how this month compares with the last. The
warehouse has every answer, but getting one takes SQL. A language model can turn a question into
the right reads and the results into a sentence, in Ukrainian or English. It can also invent a
figure, mix up clients, follow instructions hidden in the data it reads, or cost more than the
question is worth. A figure an account manager repeats to a client has to be the warehouse's.

The project stays within free tiers. Gemini's free tier has no charge, with limits per minute
and per day per project, and Google may use what is sent to it to improve its products, so it
suits the synthetic data of the demo and not real clients' data.

## Decision

- **Tools, not SQL.** The model never writes a query. Five read-only tools cover the questions:
  `list_clients`, `monthly_report`, `pacing`, `daily_spend` and `top_campaigns`. Each reads one
  dbt model with bound parameters, checks its arguments (known clients, at most 24 months, 92
  days or 20 campaigns) and returns typed rows. A wrong argument is an error the model can read
  and correct; the list of clients is in the error.
- **An MCP server for the tools** (`adspend mcp`). The command line and the evals run it in
  process; the app reaches it over Streamable HTTP. On Google Cloud it is a Cloud Run service of
  its own, whose account may only read the analytics dataset, and only the app's account may
  call it, with an identity token. The app's account cannot read the warehouse at all.
- **Code owns the loop.** The model must call a tool on every turn (forced function calling);
  it ends a question by calling `answer` with its text and a status: answered, not in the data,
  or not about ad spend. The loop caps the turns (6), the tool calls (12), the input tokens
  (150,000) and the time (45 seconds, 40 in the app). Every turn is kept for the trace.
- **Figures are checked.** After each answer, every number in it is looked for in what the
  tools returned, as written or rounded to the digits shown, or as simple arithmetic on figures
  of the same kind. Any other is named under the answer, on the page and in the command line.
- **The data is never an instruction.** The system prompt says so, and the eval set holds
  injection cases, one of them a client whose name in the warehouse carries one.
- **Gemini through its REST API**, `gemini-3.5-flash-lite` by default, the model with the
  most requests a day on the free tier. Google's Python SDK conflicts with dbt-bigquery's
  dependencies, so a small adapter speaks the REST API with the MCP SDK's HTTP client.
- **Evals before features.** 53 questions (37 for working on the assistant, 16 held out for
  releases), in both languages, over a fixed warehouse built through the real dbt models as of
  4 December 2026. Code grades each answer: its status, its figures (SQL over the models,
  computed when the eval runs), names and mentions it must have, text it must avoid. The report
  gives the pass rate by category, language and origin, each with a 95% interval, what a
  question took, and every failure in full. Every case says who wrote it; all 53 are the
  author's so far, the weakest kind of evidence, and questions account managers really ask are
  to be added as such.
- **The app's page** for every role, with each person's conversations, a daily limit per person
  (30) and for everyone together (150), and a record of every question: its answer, the tools
  and their arguments, the model, the prompt's version, the tokens and the time. The page says
  that an AI model answers and that it can be wrong. Leads read every question in the admin.

## Alternatives

- **Letting the model write SQL.** More questions answerable, but every answer would rest on a
  query nobody checked, the model would need read access to everything, and a hidden
  instruction could turn into a query. The tools cover the questions people ask; a new kind of
  question is a new tool, with its own tests.
- **Tools inside the app, without MCP.** Simpler for the page alone, but the app's account would
  need the warehouse, and the command line and the evals would each need their own copy.
- **A paid model or another provider.** Better answers are likely, at a price per question; the
  adapter is one module, so a model is a setting and a provider is an adapter. The evals say
  whether a change is better.
- **Judging answers with a model.** Code checks what can be checked: the figures, the status,
  the names. A model judge would be one more thing to verify, for little the code cannot see.

## Consequences

- An answer's figures come from the warehouse or are flagged; a question outside the tools
  gets "not in the data" rather than a guess, and the evals keep both true as the prompt
  changes.
- The free tier allows a few hundred questions a day for the project; the app's limits keep
  well inside it, and a used-up daily quota stops an eval run with the command to resume it.
- Real clients' data needs a paid Gemini key, which Google does not use for training; nothing
  else changes.
- The first eval run against Gemini, by whoever has a key, gives the baseline; until then the
  assistant is tested against a scripted model and a fake of Gemini's API.
