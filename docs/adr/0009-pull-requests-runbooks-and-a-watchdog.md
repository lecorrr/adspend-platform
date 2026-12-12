# 9. Changes through pull requests, runbooks for failures, and a watchdog outside Google Cloud

Date: 2026-12-11. Status: accepted.

## Context

Until 0.6.0, a change went straight to `main` once `make check` passed on the developer's machine,
and CI ran after it had landed. That works for one person who remembers every rule. It does not
work for a second person, and it leaves no record of what was checked or why a change was made.

On 10 December the Google Cloud billing account was suspended: the daily run did not start at
06:17 and the app stopped answering. Nobody noticed until a release's deploy failed that evening
([postmortem](../postmortems/2026-12-10-billing-account-suspended.md)). The optional failure e-mail
from Cloud Monitoring was off, because Google has announced charges for alerting policies, and it
counts failed task attempts: that day's run never got as far as an attempt, so it would most
likely have stayed silent even when on. What to do when something breaks was spread over
ARCHITECTURE's Operations list and people's heads.

## Decision

- **Pull requests only.** A ruleset on `main` ([.github/rulesets/main.json](../../.github/rulesets/main.json))
  requires a pull request, all seven CI jobs green on a branch level with `main`, every review
  thread resolved, and a merge commit. Nobody bypasses it, the owner included. While one person
  works on the project no approval is required, because GitHub does not let authors approve their
  own pull requests; with a second developer, one approval and the code owner's. Another ruleset
  keeps release tags `v*` from being moved or deleted, since a tag deploys.
- **A checklist and a reviewer's guide** ([docs/review.md](../review.md)) that put who can reach
  what, what leaves the system, migrations and failures before style, and say how to comment.
- **Releases tagged by a script after the merge** (`make tag`), which checks that the version
  agrees in every file, that the CHANGELOG has the section, and that `main` is clean and level with
  GitHub. The section becomes the tag's message and the release notes.
- **A runbook per symptom** ([docs/runbooks](../runbooks/README.md)), each with what to check, the
  fix and how to know it worked, and **blameless postmortems** when people were affected, whose
  actions become tests, alerts, guards or runbook lines.
- **A watchdog outside Google Cloud.** A scheduled workflow reads the app's public
  `/api/v1/health` every morning. When the app does not answer, or yesterday's pacing is not in by
  07:30 in Kyiv, the workflow fails, so GitHub e-mails its owner, and it opens an incident issue
  that links the runbooks; the first healthy morning closes it. It costs nothing and still sees a
  project that has stopped altogether.
- **Dependencies through Dependabot**, weekly and grouped, taking only releases at least a week
  old, through the same pull requests and checks.

## Alternatives

- **Cloud Monitoring's alert** (`alert_email`, already in `infra/`): it sees failed task attempts
  only, not a run that never started, an app that is down or data that never reached the app, and
  it lives in the project it watches. It stays as an option.
- **A dead man's switch at a third party** (healthchecks.io and the like): the job pings at the end
  of each run. Free, but another account and another secret, and it would not see the app.
- **Squash merges:** one commit per pull request. Not chosen: the commits are small and written to
  be read one by one, and `git bisect` should land on one of them.
- **Pushing to `main` as before**, with CI after the fact: no record of the review, and nothing to
  stop a red build from deploying when it is tagged.

## Consequences

- Every change, Dependabot's included, waits for CI, about four minutes, before it lands.
- `/api/v1/health` is public. It names the release and two dates and nothing of any client, and
  `tests/web/test_api.py` keeps the list of public routes closed.
- The data is due at 07:30 in Kyiv (`ADSPEND_WEB_DATA_DUE`); a later schedule in `infra/` needs a
  later due time too. The watchdog runs at 05:47 UTC, 07:47 in Kyiv in winter and 08:47 in summer,
  so a problem that starts after it waits for the next morning or for a person. Since 12 December
  it runs again two hours later, because GitHub may start a scheduled run late or drop it.
- GitHub stops scheduled workflows in a public repository after 60 days without activity; the
  [tech debt register](../tech-debt.md) tracks it and the runbooks say how to turn it back on.
