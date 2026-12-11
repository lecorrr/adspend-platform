# 6. Monthly billing in ERPNext, as drafts from settled months

Date: 2026-12-04. Status: accepted.

## Context

The agency bills each client once a month. For some clients it buys the media on its own ad
accounts and invoices the spend on with its fee; others pay the platforms with their own cards
and pay the agency the fee alone. The fee is a share of the month's spend, at least a monthly
minimum. The warehouse already holds each client's spend per platform and day, in hryvnias at
each day's NBU rate, and the agency keeps its books in ERPNext.

Three things make billing risky. The platforms revise recent days for a while, so a month billed
on its first morning would not match the platforms' final figures. An invoice, once submitted,
posts to the ledger and can only be cancelled and amended, so a wrong one costs an accountant
more than checking a right one. And a run that is repeated, by a person or by a retry, must not
invoice a month twice.

## Decision

- **Terms per client:** the fee in per cent, the monthly minimum, whether the spend is invoiced
  on, and the days to pay after the month's end. The app keeps them, where leads edit them, and
  the accounts file can hold them in a billing table for runs without the app. The core checks
  both against the same rules, and the app's database holds each rule as a constraint.
- **Settled months only:** a month is billed once the warehouse covers some days past its end,
  three by default. The model `client_billing_months` carries the last day the data covers, so
  a warehouse the daily run has not refreshed cannot pass for a settled one.
- **Statements in the core:** one line per platform for the spend when it is invoiced on, then
  the fee: the share of the month's spend rounded half up to kopecks, or the minimum when that
  is more. A client without terms or without spend is skipped with the reason, so none goes
  unaccounted for.
- **Drafts, which people submit:** the run writes draft sales invoices through ERPNext's REST
  API as a user whose only role may read and write customers and draft invoices, and nothing
  else: not submit, cancel, delete or export. An accountant checks and submits them.
- **One invoice per client and month:** a custom field holds the client and month, unique in
  ERPNext, and the run finds the month's invoice by it. A draft the run saved last is brought up
  to date with the statement, saved with its version so it cannot overwrite a save it has not
  seen. A draft someone else saved since, a submitted invoice and a cancelled one are left as
  they are; for a submitted one the run says whether its amounts still match.
- **Customers linked by client id**, in a second custom field. A customer of the client's name
  that is linked to no client is not taken over: it may be the one entered by hand before, and
  an accountant links it by filling in the field.
- **ERPNext v16 in Docker** for development and CI, set up from scratch on each CI run. The
  billing tests run against a fake of its API and, in CI, the same tests against the real one.

## Alternatives

- **Submitting the invoices automatically.** Faster, but a mistake would reach the ledger and the
  client before a person saw it. Drafts cost an accountant a minute per client.
- **Invoices in the app.** It would have to grow numbering, taxes, the ledger and payments,
  which the accounting system already has, and the books would have two sources.
- **A hosted ERPNext.** Frappe Cloud has no free plan. The local and CI stack is free and the
  same version; a real site is a URL and two keys away.
- **One key for everything.** The administrator's key is needed once, to make the fields,
  items, role and user; the monthly run carries a key that can do nothing else, so a leak of it
  cannot touch the ledger.

## Consequences

- Billing a month is one command, `adspend bill`, and running it again is safe.
- A correction after submission is the accountant's, with a credit note; the run points it out
  when a submitted invoice no longer matches the spend.
- Invoices are in hryvnias only: setup refuses a company that keeps its books in another
  currency.
- The run is not scheduled in the cloud yet: a monthly Cloud Run job needs an ERPNext it can
  reach and the billing key in Secret Manager.
- The fake has to keep up with ERPNext; the contract tests in CI fail when the two differ.
