# The assistant does not answer

**You see:** the Assistant page or `adspend ask` shows an error instead of an answer, or says the
day's questions are used up.

**It means:** one of three parts did not do its share: Gemini, the warehouse's MCP server, or the
limits the app keeps.

## Check

1. The admin's **Exchanges**, for leads: each question with its status, error, tools and timing.
2. The message itself: the table "When it does not answer" in
   [docs/setup/assistant.md](../setup/assistant.md) says what each one means and what fixes it.
3. On Google Cloud, the MCP server's log:

   ```sh
   gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="adspend-mcp"' --project="$PROJECT" --freshness=1h --limit=50 --format='value(textPayload)'
   ```

## The usual cases

- **The day's questions are used up.** Each person has 30 a day and everyone together 150, from
  midnight in Kyiv (`ADSPEND_WEB_ASSISTANT_DAILY_QUESTIONS`, `..._DAILY_TOTAL`). They keep the
  project inside Gemini's free requests a day; raise them only within that.
- **Gemini's daily quota is used up.** It starts again at midnight Pacific time, about 10:00 in
  Kyiv. A key from a project with billing would be charged instead, so do not "fix" it that way.
- **The MCP server refuses the app.** The app calls it with an identity token for the server's own
  address; `ADSPEND_WEB_ASSISTANT_MCP_AUDIENCE` must be that address and the app's account must be
  allowed to invoke the service, both set by Terraform with `assistant = true`.
- **A wrong or deleted key.** A new key from AI Studio, as a new version of
  `adspend-gemini-api-key` ([secrets](secrets.md)).

## Done when

A question on the page gets an answer, and its exchange in the admin shows no error.
