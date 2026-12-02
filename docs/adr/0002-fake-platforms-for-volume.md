# 2. Fake platforms for volume, sandboxes for formats

Date: 2026-12-02. Status: accepted.

## Context

Development and CI cannot use real client accounts. Each platform offers a sandbox or test
account, but those never deliver ads: every report comes back empty or with zeros. Pagination,
window splitting, throttling, partial failures and the arithmetic of real volumes cannot be
seen there.

## Decision

- A fake of the four APIs (`adspend.fakeads`) serves deterministic synthetic results for the
  configured accounts, in each platform's own paths, JSON and error envelopes, and can
  inject throttling and server errors by script or by rate.
- The synthetic data is a pure function of seed, campaign and day, so any window reads the
  same numbers. Only the current day (half over) and conversions (still arriving) depend
  on the as-of date, as on the real platforms.
- The sandboxes, through `make live`, are the reference for access and formats. The raw
  archive of a live run holds real answers, which can be copied into the tests when a
  format question comes up.

## Consequences

- The whole pipeline runs and is tested without credentials, in seconds, and the demo
  shows realistic volume.
- The fake encodes our reading of each API's format. Where that reading is wrong, the
  connector tests pass and only the live checks fail, so the live checks are run after
  every connector change and before each release.
- The fake is code to maintain; it stays small by serving only what the connectors ask for
  and refusing the rest with the platform's own error.
