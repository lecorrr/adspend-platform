# Reviewing a change

Every change reaches `main` through a pull request whose checks have passed: the ruleset in
[.github/rulesets/main.json](../.github/rulesets/main.json) allows nothing else, the owner
included. A review is there to catch what the checks cannot: a missing permission check, a
migration the running release would trip on, a failure nobody would hear about. Style is the
linter's job.

## Before asking for a review

- Keep it small: one concern, ideally under 400 changed lines without the lock file. A refactor
  and a behaviour change go in separate pull requests, or at least separate commits.
- Read your own diff on GitHub once, as the reviewer will, and tick the checklist in the
  description. Say in "How it was checked" what ran where, and what could not be checked.
- `make check` passes locally; CI runs the same and more.

## What to look at, in this order

The order is by cost: an access mistake leaks data, a style mistake costs a minute. A missing
check leaves no wrong line to point at, so the first three are looked for on purpose.

1. **Who can reach it.** Every page needs `login_required` and a permission, every change to a
   client goes through `can_manage`, and every API route checks its caller. The one public route,
   `/api/v1/health`, tells nothing of any client; `test_api.py` keeps the list of public routes
   closed, so a new one fails the tests until it is added there on purpose. Look for the test
   that is refused: not signed in, without the permission, the manager of another client.
2. **What leaves the system.** Logs, error messages, alerts, issues the watchdog opens, prompts
   to Gemini: ids and amounts, never tokens, keys or what someone typed into the assistant.
3. **Migrations and contracts.** A migration only adds what the running release does not use yet,
   because the deploy migrates before the new revision serves; a column goes one release after
   the code stops reading it. The landing contract and the API's documents change in step on
   both sides, with a test that parses one with the other.
4. **Failures.** What happens when the platform, BigQuery, ERPNext, n8n or Gemini answers late,
   wrongly or not at all: a retry with a limit, a message that says what to do, and a runbook in
   [docs/runbooks](runbooks/README.md) for anything that someone would have to act on.
5. **Tests.** A fix has a test that failed before it. Each rule has a test that breaks it, with
   the message asserted. Tests against Postgres, ERPNext or n8n run in CI, not only on fakes.
6. **Readability.** Names with their units, functions that do one thing, comments that say why.

## How to comment

Prefix each comment, so the author knows what has to change before the merge:

- **blocking:** a bug, a security or data problem, a missing test for a rule. The pull request
  waits for it.
- **question:** something the reviewer does not understand yet. Often the answer belongs in the
  code as a comment or a better name.
- **nit:** taste. The author may take it or leave it, and says which.

Comment on the code, not the person, and suggest the change when it is small
(GitHub's suggestion block). Resolve a thread when it is answered; the ruleset wants every thread
resolved before the merge.

## Merging

- The checks are green and the branch is level with `main` (the ruleset asks for both).
- Merge with a merge commit, so the branch's commits stay as they were written, and delete the
  branch.
- A pull request that releases is tagged after the merge with `make tag`; CONTRIBUTING.md has
  the steps.

## Alone, and with a team

While the owner works alone, the ruleset requires no approval, because GitHub does not let an
author approve their own pull request; the review is the author's own pass over the diff with
the checklist, best after a break. With a second developer, set
`required_approving_review_count` to 1 and `require_code_owner_review` to true in the ruleset,
give the areas in [.github/CODEOWNERS](../.github/CODEOWNERS) their owners, and apply it again.
A review is then due within one working day; a pull request that waits longer is mentioned in
the team's chat, not left to age.

## Dependabot's pull requests

Dependabot opens them weekly, for releases at least a week old. Read the dependency's release
notes for anything that changes behaviour, check that CI is green, and merge. A major version
gets its own pull request and a look at the migration guide; one that needs code changes is
taken over by a person.

Some versions are decided outside this repository, so Dependabot leaves them alone
([.github/dependabot.yml](../.github/dependabot.yml)): Postgres's major follows Neon, ERPNext's
major is a project of its own, its MariaDB and Redis follow frappe_docker, and Python's version
follows `.python-version`. uv is pinned in the Dockerfile and in the workflows, so a person moves
it in both at once; a test fails while they differ.
