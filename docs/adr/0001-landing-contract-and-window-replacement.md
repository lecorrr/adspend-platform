# 1. One landing contract, and windows replaced on every run

Date: 2026-12-02. Status: accepted.

## Context

Google Ads, Meta and TikTok report the same ideas (impressions, clicks, spend, conversions)
under different names, units and definitions, and they keep revising recent days:
conversions arrive days after the click, and Meta attributes up to 7 days later. An agency
needs one table it can trust across platforms, and loads that can be repeated after any
failure.

## Decision

- Every connector maps its answers to one contract, `CampaignDay`: one row per campaign and
  account-local day, money as integer micros in the account's currency, link clicks as
  clicks, and the conversions the account is configured to count. Platform details that
  have no column go to a JSON `extra` column.
- Each run fetches every account's recent window again (Google Ads 30 days, Meta and TikTok
  7, configurable per account) and replaces it: delete the window, insert the rows, in one
  transaction.
- Raw answers are archived before the rows are checked.
- Business logic (currency conversion, pacing, reports) is modelled in the warehouse, not
  in the connectors.

## Consequences

- A run is idempotent; re-running after a failure or for a backfill is always safe.
- Revisions inside the window are picked up; revisions older than the window are not. The
  lookback can be raised per account.
- Each run re-reads the window, which costs API quota. At agency scale (tens of accounts,
  30 days, a few campaigns each) this is a few hundred requests a day, well inside the
  limits.
- Changing the contract means a migration and a change in every connector, which is
  deliberate: the contract is the one thing every later milestone depends on.
