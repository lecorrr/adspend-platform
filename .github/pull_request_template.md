## What and why

<!-- What changes for the people who use it, and why now. "Closes #N" links the issue. -->

## How it was checked

<!-- What ran and where: make check, a real service, the deployed app. And what could not be
checked here, so the reviewer knows what is left to trust. -->

## Checklist

The author ticks these before asking for a review, and the reviewer checks them again.
[docs/review.md](https://github.com/lecorrr/adspend-platform/blob/main/docs/review.md) says what
each one asks.

- [ ] **Access:** every new page, API route or command checks who is asking, and a test covers the refusal.
- [ ] **Data:** money stays in micros or `Decimal`, every new rule is a named constraint with a test, and nothing personal or secret is logged.
- [ ] **Migrations:** they only add what the running release does not use yet, and no applied migration was edited.
- [ ] **Failures:** a new way to fail says what failed and what to do, and has a runbook or a line in one.
- [ ] **Tests:** a fix comes with a test that failed before it; new rules have tests for what they refuse.
- [ ] **Docs:** README, ARCHITECTURE and the CHANGELOG's Unreleased section are up to date, with a decision record for a choice that is expensive to reverse.
- [ ] **Release:** if this pull request makes a release, the version is the same in every file `make tag` checks.
