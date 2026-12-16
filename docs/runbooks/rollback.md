# Rolling a release back

**When:** a release misbehaves and the fix will take longer than going back. Going back is safe
for the database: a release's migrations only add what the release before it ignores, and they
stay where they are.

## The app, and the MCP server

Its revisions, newest first:

```sh
gcloud run revisions list --service=adspend-web --project="$PROJECT" --region="$REGION" --limit=5
```

Send all the traffic to the one before the release:

```sh
gcloud run services update-traffic adspend-web --to-revisions=<revision>=100 --project="$PROJECT" --region="$REGION"
```

Cloud Run keeps that pin: a new revision gets no traffic of its own while it holds. Every deploy
ends it, because the workflow sends all traffic to its new revision. To end it without a deploy:

```sh
gcloud run services update-traffic adspend-web --to-latest --project="$PROJECT" --region="$REGION"
```

The same commands with `adspend-mcp` roll the MCP server back.

## The daily job

The registry keeps the two newest images of each kind, tagged with their commit, and deletes the
others once they are a day old. The previous release's image, by its tag:

```sh
gcloud artifacts docker images describe "$REGION-docker.pkg.dev/$PROJECT/adspend/adspend:$(git rev-list -n 1 v0.6.0)" --format='value(image_summary.fully_qualified_digest)'
```

```sh
gcloud run jobs update adspend-daily --image=<the digest above> --project="$PROJECT" --region="$REGION"
```

## Everything, from an older tag

When its images are gone, or several parts have to go back together, deploy the older release
again. Its own workflow builds its images, deploys them and runs the job once:

```sh
gh workflow run deploy.yml -R lecorrr/adspend-platform --ref v0.6.0
```

## Done when

`python3 scripts/watchdog.py --url "$APP_URL" --check-only` names the release you went back to.

## Then

The release that misbehaved is fixed in a pull request and released as a new patch version. A tag
is never moved or used twice.
