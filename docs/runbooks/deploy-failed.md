# A deploy failed

**You see:** the Deploy workflow is red for a release tag.

**It means:** one step failed and the ones after it did not run. Each step leaves things working:

| Step | What it changes | If a later step fails |
| --- | --- | --- |
| Build the images | Nothing in the cloud | |
| Push the images | New images in the registry, which nothing runs yet | |
| The MCP server | Its new revision serves the assistant | The previous app works with it |
| Migrate the app's database | The new tables and columns | The previous app ignores them |
| Deploy the app | Its new revision, once it starts | If it does not start, the previous revision keeps serving |
| Point the job at the image and run it | The daily job uses the new image from now on | |

## Check

```sh
gh run list -R lecorrr/adspend-platform --workflow=deploy.yml --limit=3
```

```sh
gh run view <run id> -R lecorrr/adspend-platform --log-failed | tail -100
```

| Step and what it says | Why | Fix |
| --- | --- | --- |
| auth: the token cannot be exchanged or is refused | Google trusts only this repository's `v*` tags; a branch or a fork fails here by design | Release from a tag |
| Build: a package cannot be resolved or downloaded | The registry or the network | Rerun; a broken lock is fixed in a pull request |
| Push: `requires billing to be enabled` | Billing is off | [billing-blocked](billing-blocked.md) |
| Push: permission denied on the repository | The deploy account lost its grant | `terraform -chdir=infra apply` |
| The MCP server: the service cannot be found | `GCP_MCP_SERVICE` is set while `assistant = false` | Apply Terraform with `assistant = true`, or delete the variable |
| Migrate | | [migration-failed](migration-failed.md) |
| Deploy the app: the revision did not become ready | The new release fails at start | The log query in [app-down](app-down.md), for the new revision; the old one still serves |
| The job's run failed | | [daily-run-failed](daily-run-failed.md). The job already uses the new image, so fix forward or point it back ([rollback](rollback.md)) |

## Fix

Fix the cause, then rerun only what failed; the steps that passed are safe to repeat:

```sh
gh run rerun <run id> -R lecorrr/adspend-platform --failed
```

A fix in the code is a new release, a patch version, never a moved tag: the ruleset for release tags
refuses to move or delete one.

## Done when

The run is green, and `python3 scripts/watchdog.py --url "$APP_URL" --check-only` names the new
version.
