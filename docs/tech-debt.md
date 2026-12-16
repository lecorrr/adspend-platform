# Technical debt

The shortcuts we know about, what each costs now, and the fix. An item leaves this page in the pull
request that fixes it, or with a line saying why we live with it. The monthly
[cost review](runbooks/cost-review.md) is when the list is read again and re-ordered; new items come
from reviews, incidents and the cost review.

Sizes are those of the issue forms: S up to half a day, M up to two days, L up to a week.

| Item | What it costs now | The fix | Size | Since |
| --- | --- | --- | --- | --- |
| No restore of the app's database has ever been tried | Neon keeps a history to restore from, but nobody knows how long a restore takes or whether the app comes back from one | A scripted restore into a Neon branch, the app pointed at it, and a check of the counts; then a drill every quarter | M | 0.4.0 |
| Neon's free plan keeps six hours of the app's history | Damage found later than that, the next morning say, cannot be undone: there is no other copy of the app's database ([restore](runbooks/restore.md)) | A nightly `pg_dump` to a Cloud Storage bucket that keeps 30 days of versions, restored in the drill too | M | 0.4.0 |
| The app's secrets are read when an instance starts, as `latest` | Rotating one needs a forced new revision ([secrets](runbooks/secrets.md)); forget it, and the old value lives on until instances are replaced | Pin each secret to a version in Terraform, so a rotation is a reviewed change that deploys itself | M | 0.4.0 |
| The cloud app's alerts stay on its pages | Account managers hear of an alert only when they open the app; n8n runs only on a developer's machine ([decision record 8](adr/0008-alerts-to-telegram-through-n8n.md)) | n8n somewhere always on, or e-mail from the app through a free tier | L | 0.6.0 |
| The live connectors were tested against sandboxes and recorded answers only | The cloud runs synthetic data; the first real accounts may answer in ways the sandboxes did not | Connect one real account per platform in a test project, and keep its answers as fixtures | L | 0.1.0 |
| GitHub stops scheduled workflows after 60 days without activity in a public repository | The watchdog could go quiet after two calm months; GitHub e-mails before it does | Turn it back on when that e-mail comes ([the watchdog](runbooks/README.md#the-watchdog)); a release every two months avoids it | S | 0.7.0 |
| The watchdog runs when GitHub's scheduler gets to it | From 12 to 15 December its runs started 14 to 20 hours late, so its incident issue opens late; the uptime monitor's e-mail is the alert | Accepted while the uptime monitor alerts; an outside scheduler could start it on time, with a token kept by a third party | S | 0.7.0 |
| The uptime monitor e-mails one person, on a free plan for non-commercial use | If that inbox goes unread or the account lapses, nobody hears; a business may not use the free plan | A team account with a second contact, or a paid plan, once there is a team or a client | S | after 0.7.0 |
| The deploy does not retry a job that Cloud Run failed to start | A transient refusal, as on 10 December, fails the release, and someone reruns it by hand | Accepted for now: a retry would also repeat real failures ([postmortem](postmortems/2026-12-10-billing-account-suspended.md)) | S | 0.7.0 |
| Compose's images are pinned by tag, not by digest | A tag that moves changes the local stack and CI without a pull request | Pin them by digest; Dependabot already proposes their updates | S | 0.7.0 |
| One person administers the billing account and the project | When that person is away, nobody can fix a suspended account or a lost permission | A second administrator once the team has a second person | S | 0.3.0 |
| Artifact Registry can pass its free 0.5 GB | Two versions of each image can cost a few cents a month | Keep one previous version, or slim the job's image | S | 0.4.0 |
