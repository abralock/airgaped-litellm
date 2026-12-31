# Operations

Examples use the `prod` namespace `litellm-prod`; use `litellm-test` for test.

## Adding a user

1. Log in to `https://<hostname>/ui` as an admin.
2. **Internal Users → Invite User**, enter their email, role **Internal User**.
3. Send them the invite link LiteLLM shows. They set a password, log in, and create their
   own keys. [users.md](users.md) is the page to send along.

New users get role `internal_user`: they can create, view and delete their own keys and
see their own spend, but can't add users. Remove a user from the same page. Their keys
stop working immediately.

## Limits

They live in `deploy/base/config.yaml` under `litellm_settings`:

| Setting | Default | Meaning |
| --- | --- | --- |
| `default_internal_user_params` | `user_role: internal_user`, `max_budget: 500`, `budget_duration: 7d` | New users' role and weekly limit (USD) |
| `timezone`, `budget_reset_time` | `Asia/Taipei`, `"00:00"` | Weekly limits reset Monday 00:00 Taiwan time |
| `default_key_generate_params` | `duration: 30d` | Applied to keys created without an expiry |
| `upperbound_key_generate_params` | `duration: 30d` | The longest any key may last |

Each person has one [weekly limit](#weekly-limits) covering all their keys
(`apply_user_budget_to_team_keys: true` under `general_settings`). Keys have no spending
limit of their own. Spend is recorded per key and per user (**Usage** in the UI), and the
[shared-key report](#shared-keys) watches for misused keys.

LiteLLM applies the upper bound to admins too. The `litellm-key-expiry` job (every 10
minutes) also makes sure no key expires more than 30 days from now, including keys
created before the limit was lowered and keys LiteLLM creates without an expiry. To change that, edit the interval in
`deploy/base/key-expiry.yaml` together with `duration` above.

Spend is estimated from LiteLLM's bundled price list. The image doesn't download price
updates (that would need internet), so new models may show zero cost until you upgrade
LiteLLM.

After editing `config.yaml`, apply the overlay again. The ConfigMap's name changes with its
content, so the pods restart with the new config automatically.

## Weekly limits

Everyone may spend **$500 a week** across all their keys, personal and team. Members of a
team that allows more get that instead, and an admin can give one person their own limit.
Spend resets every **Monday 00:00 Taiwan time**. Once someone reaches their limit, every
call with any of their keys is refused (`ExceededBudget: User=... over budget`) until
the reset. Admins' own accounts are limited too; only the master key has no limit.

The `litellm-weekly-limits` job (every 10 minutes) sets each person's limit to:

1. their own `"weekly_limit_usd"`, if an admin set one in their metadata, otherwise
2. the highest `"weekly_limit_usd"` of their teams, but never less than
3. `DEFAULT_LIMIT_USD` (500, in `deploy/base/weekly-limits.yaml`).

So joining or leaving a team, or changing a team's limit, takes effect within 10 minutes.
Don't change a user's budget in the UI: the job puts it back. LiteLLM's free version
can't make someone a team admin, so only proxy admins change limits.

Give a team $1000 a week per member (or create it with the same `metadata`):

```sh
curl https://<hostname>/team/update -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H "Content-Type: application/json" \
  -d '{"team_id":"<team id>","metadata":{"weekly_limit_usd":1000}}'
```

Give one person their own limit, higher or lower than their teams' (remove
`weekly_limit_usd` from their metadata to go back to the team or default limit):

```sh
curl https://<hostname>/user/update -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H "Content-Type: application/json" \
  -d '{"user_id":"<user id>","metadata":{"weekly_limit_usd":800}}'
```

Each of `/team/update` and `/user/update` replaces the whole `metadata`, so include any other
metadata keys the team or user already has (see `/team/info?team_id=...` or
`/user/info?user_id=...`).

Each change is logged as one line, `weekly limit: <user> <old> -> <new> (<why>)`:

```sh
kubectl -n litellm-prod get jobs -l app.kubernetes.io/name=litellm-weekly-limits
kubectl -n litellm-prod logs job/<latest litellm-weekly-limits job>
```

To apply a change straight away:
`kubectl -n litellm-prod create job --from=cronjob/litellm-weekly-limits limits-manual-$(date +%s)`.

To change the default, edit `DEFAULT_LIMIT_USD` in `deploy/base/weekly-limits.yaml` and
`max_budget` in `config.yaml` together. To change the reset time, edit `TIMEZONE` in the
job together with `timezone` and `budget_reset_time` in `config.yaml`. LiteLLM's weekly
reset is always on a Monday.

### Letting a project manager see everyone's limits

Invite them (or change their role) as **Proxy Admin Viewer** (`proxy_admin_viewer`).
They see every user's weekly limit and spend on the **Internal Users** page, and every
team on **Teams**, but can't change anything.

For a table of everyone (admin, from the database):

```sh
kubectl -n litellm-prod exec litellm-postgres-0 -- psql -U litellm -d litellm -c "
SELECT coalesce(u.user_email, u.user_id) AS person, u.max_budget AS weekly_limit_usd,
       round(u.spend::numeric, 2) AS spent_this_week_usd,
       to_char(u.budget_reset_at AT TIME ZONE 'UTC' AT TIME ZONE 'Asia/Taipei', 'YYYY-MM-DD HH24:MI') AS resets_taiwan_time,
       (SELECT string_agg(coalesce(t.team_alias, t.team_id), ', ') FROM \"LiteLLM_TeamTable\" t
         WHERE t.team_id = ANY (u.teams) AND t.team_id <> 'litellm-dashboard') AS teams
FROM \"LiteLLM_UserTable\" u WHERE u.user_id <> 'default_user_id'
ORDER BY u.spend DESC;"
```

## Upgrading LiteLLM

1. Pick the new version on [LiteLLM's releases](https://github.com/BerriAI/litellm/releases)
   and get the digest of the official non-root image:
   `docker buildx imagetools inspect ghcr.io/berriai/litellm-non_root:<version>`.
2. In `Dockerfile`, change `ARG LITELLM_VERSION=` and the `@sha256:` digest together.
3. Run the tests locally or let CI run them (README), then tag the release:
   `git tag v<version>-r1 && git push origin v<version>-r1`. For a release candidate use
   `-rc1`, which doesn't move `:latest`.
4. Roll out from [rollout.md](rollout.md) step 2. The database step migrates the schema
   before the new gateway pods start.

To ship a fix without a LiteLLM upgrade (for example a manifest change), tag the same
version with the next revision: `v1.110.3-r9`.

**Upgrading to `v1.110.3-r3`:** keys now last at most 30 days with a $20 budget. Within 10
minutes of the rollout, existing keys that expire more than 30 days from now are cut to
30 days from now, so people have a month to create new ones. Their budgets stay as
they were until then. Tell users before you roll out ([users.md](users.md) has the new
limits).

**Upgrading to `v1.110.3-r4`:** only the shared-key report changes. Calls made with a key
that isn't in the database are now listed as `(unknown key: master, deleted or invalid)`
instead of `(master key or deleted key)`. Update any log alert that matches the old text.

**Upgrading to `v1.110.3-r5`:** budgets are gone (keys still expire after 30 days). New
users and keys get no budget, but users and keys created earlier keep the $50 / $20
stored with them. After the rollout, clear those once and restart the gateway so it
drops cached limits:

```sh
kubectl -n litellm-prod exec litellm-postgres-0 -- psql -U litellm -d litellm \
  -c "UPDATE \"LiteLLM_UserTable\" SET max_budget = NULL, budget_duration = NULL, budget_reset_at = NULL WHERE max_budget IS NOT NULL" \
  -c "UPDATE \"LiteLLM_VerificationToken\" SET max_budget = NULL, budget_duration = NULL, budget_reset_at = NULL WHERE max_budget IS NOT NULL"
kubectl -n litellm-prod rollout restart deploy/litellm
```

This removes every user and key budget, including any an admin set by hand. Expiry
dates don't change.

**Upgrading to `v1.110.3-r6`:** adds `bedrock/deepseek` (DeepSeek V3.2). **Before** the
rollout, add the `InvokeDeepSeekInUsEast1` statement from [rollout.md](rollout.md) step 1
to the gateway's IAM policy, or DeepSeek calls fail with `AccessDeniedException`. With a
Bedrock API key (test) nothing changes. Existing keys can use it right away.

**Upgrading to `v1.110.3-r7`:** only the nightly report changes. It adds
`possible shared user:` lines (one user's keys together used from 3 or more addresses)
and `too many keys:` lines (more than 5 usable keys), with a summary line for each. The
existing `possible shared key:` lines and their summary are unchanged, except that keys
deleted before the report runs are now listed by name and owner (read from the call log)
instead of as an unknown key. Add the two new prefixes to your log alerts. The first report may list users who already hold many keys:
see [A user who creates many keys](#a-user-who-creates-many-keys).

**Upgrading to `v1.110.3-r8`:** [weekly limits](#weekly-limits). Within 10 minutes of the
rollout everyone gets $500 a week, or their team's `weekly_limit_usd` once you set one.
What counts against this first week is what each person spent since Monday 00:00 Taiwan
time, so anyone who already spent more than their limit this week is blocked until next
Monday: set team limits (or raise a person's) right after the rollout if that would hurt.
The new `litellm-weekly-limits` job needs the updated Postgres NetworkPolicy, which is in
the same bundle. Nothing changes in AWS.

## Shared keys

A key works for anyone who has it, and any user can create as many keys as they like
(in the UI or with `/key/generate`; LiteLLM has no per-user limit). The gateway can't stop
sharing, but it can notice. LiteLLM records the client address of every call. Every night
at 03:00 UTC the `litellm-key-sharing` job reports three things, one line per finding:

```
possible shared key: build-scripts owner=jane@example.com addresses=4 [10.1.2.3 10.1.7.9 10.4.0.2 10.4.0.8]
possible shared user: sam@example.com keys=6 addresses=6 [10.1.2.3 10.1.4.4 10.2.0.7 10.2.0.9 10.3.1.1 10.4.0.5]
too many keys: sam@example.com active_keys=14
key-sharing report: 1 key(s) used from 3 or more addresses in the last 7 days
key-sharing report: 1 user(s) whose keys together were used from 3 or more addresses in the last 7 days
key-sharing report: 1 user(s) with more than 5 active keys
```

- `possible shared key:` one key used from 3 or more addresses in the last 7 days.
- `possible shared user:` one user's keys **together** used from 3 or more addresses (and
  at least 2 of their keys used). This catches a user who creates a key per person and
  hands them out: each key alone has one address and never shows up as a shared key.
- `too many keys:` a user holding more than 5 usable keys (not expired, not blocked). Each
  UI login also creates a key in team `litellm-dashboard`; those aren't counted.

Owners and key names are read from the call log, which keeps them with every call, so
deleting keys before 03:00 hides nothing: deleted keys are still listed by name and owner.
A line for `(unknown key: master, deleted or invalid)` means calls with a key that has no
name: the master key (`owner=default_user_id`), a mistyped or guessed key
(`owner=unknown`; LiteLLM logs refused calls too), or a deleted key that never had a name.
From several addresses, check whether the master key has leaked, or whether someone is
trying keys.

Read the latest report:

```sh
kubectl -n litellm-prod get jobs -l app.kubernetes.io/name=litellm-key-sharing
kubectl -n litellm-prod logs job/<latest litellm-key-sharing job>
```

Run it now with
`kubectl -n litellm-prod create job --from=cronjob/litellm-key-sharing sharing-manual-$(date +%s)`.
If your log platform collects pod logs, alert on lines starting `possible shared key:`,
`possible shared user:` or `too many keys:`.

A listed key or user isn't proof of sharing: laptops change address between office, VPN
and home, and one person may use several machines. Ask the owner first. If a key is
shared, delete it in the UI (**Virtual Keys**), and invite the other people as users of
their own. Change the window and thresholds with `DAYS`, `MIN_ADDRESSES` and `MAX_KEYS`
in `deploy/base/key-sharing.yaml`.

### A user who creates many keys

Set `ADMIN_KEY` to the master key (or your named admin's key) and `GW` to the gateway's
address, for example `https://litellm.example.internal`.

1. **See who holds the most keys** (UI login keys excluded):

   ```sh
   kubectl -n litellm-prod exec litellm-postgres-0 -- psql -U litellm -d litellm -c "
   SELECT user_id, count(*) AS keys, min(created_at)::timestamp(0) AS first, max(created_at)::timestamp(0) AS last
   FROM \"LiteLLM_VerificationToken\"
   WHERE user_id IS NOT NULL AND coalesce(team_id, '') <> 'litellm-dashboard'
   GROUP BY user_id ORDER BY keys DESC LIMIT 10"
   ```

2. **See whether the keys were used, and from how many machines** (works for deleted
   keys too):

   ```sh
   kubectl -n litellm-prod exec litellm-postgres-0 -- psql -U litellm -d litellm -c "
   SELECT count(DISTINCT api_key) AS keys_used,
          count(DISTINCT trim(split_part(requester_ip_address, ',', -1))) AS addresses,
          count(*) AS calls, round(sum(spend)::numeric, 2) AS spend
   FROM \"LiteLLM_SpendLogs\"
   WHERE metadata->>'user_api_key_user_id' = '<user id>' AND \"startTime\" > now() - interval '30 days'"
   ```

   Many addresses: the keys were handed out. No calls: they were only created.

3. **Stop that user creating keys.** As `internal_user_viewer` their keys still call
   models, but creating keys is refused:

   ```sh
   curl -s $GW/user/update -H "Authorization: Bearer $ADMIN_KEY" -H 'Content-Type: application/json' \
     -d '{"user_id":"<user id>","user_role":"internal_user_viewer"}'
   ```

4. **Delete their keys**, then create one for them yourself if they should keep access
   (admins can create keys for a viewer):

   ```sh
   KEYS=$(curl -s "$GW/key/list?user_id=<user id>&size=100" -H "Authorization: Bearer $ADMIN_KEY" \
     | python3 -c 'import sys,json; print(json.dumps(json.load(sys.stdin)["keys"]))')
   curl -s $GW/key/delete -H "Authorization: Bearer $ADMIN_KEY" -H 'Content-Type: application/json' \
     -d "{\"keys\": $KEYS}"
   ```

   `size=100` lists up to 100 keys; repeat until the list is empty.

To stop everyone except admins from creating keys, add this under `litellm_settings:` in
`deploy/base/config.yaml` and apply the overlay. Users then get every key from an admin:

```yaml
  key_generation_settings:
    personal_key_generation:
      allowed_user_roles: ["proxy_admin"]
```

**Check once after installing** that LiteLLM sees real client addresses rather than one
address for everyone (for example a load balancer in front of the ingress that doesn't
pass the client address on):

```sh
kubectl -n litellm-prod exec litellm-postgres-0 -- psql -U litellm -d litellm -c \
  "SELECT requester_ip_address, count(*) FROM \"LiteLLM_SpendLogs\" GROUP BY 1 ORDER BY 2 DESC LIMIT 10"
```

Calls from different people should show different addresses. If they all show the same
one, the report can't tell callers apart: ask the cluster team how to keep the client
address (for ingress-nginx behind a load balancer, `use-proxy-protocol` or
`use-forwarded-headers` in its ConfigMap), then run the query again. The report uses the last address in
`X-Forwarded-For`, the one the ingress added, so a client can't hide by sending a fake
header.

## Backups and restore

`litellm-backup` runs every night at 02:00 UTC. It writes
`/backups/litellm-<timestamp>.dump` (`pg_dump -Fc`) to the `litellm-backups` volume and
deletes dumps older than 7 days. The volume is in the same cluster: for disaster recovery,
also copy the dumps somewhere else with your usual backup tooling.

Run a backup now:

```sh
kubectl -n litellm-prod create job --from=cronjob/litellm-backup backup-manual-$(date +%s)
```

Restore a dump (this replaces the current users, keys and spend data):

```sh
kubectl -n litellm-prod scale deploy/litellm --replicas=0
kubectl -n litellm-prod apply -f - <<'EOF'
apiVersion: batch/v1
kind: Job
metadata:
  name: litellm-restore
spec:
  backoffLimit: 0
  template:
    metadata:
      labels:
        app.kubernetes.io/name: litellm-backup   # allowed through the Postgres NetworkPolicy
    spec:
      restartPolicy: Never
      securityContext: {runAsNonRoot: true, runAsUser: 70}
      containers:
        - name: restore
          image: REPLACE_WITH_YOUR_HARBOR/airgaped-litellm-postgres:<tag>
          command: ["/bin/sh", "-ec"]
          args:
            - pg_restore --clean --if-exists -h litellm-postgres -U litellm -d litellm /backups/<file>.dump
          env:
            - name: PGPASSWORD
              valueFrom: {secretKeyRef: {name: litellm-postgres, key: POSTGRES_PASSWORD}}
          volumeMounts: [{name: backups, mountPath: /backups}]
      volumes:
        - name: backups
          persistentVolumeClaim: {claimName: litellm-backups}
EOF
kubectl -n litellm-prod wait --for=condition=complete job/litellm-restore --timeout=15m
kubectl -n litellm-prod logs job/litellm-restore
kubectl -n litellm-prod delete job litellm-restore
kubectl -n litellm-prod scale deploy/litellm --replicas=2
```

List the available dumps with
`kubectl -n litellm-prod logs job/<latest backup job>`. Every backup run prints the
directory listing.

## Rotating credentials

Update one key in the Secret without touching the others, then restart the gateway:

```sh
kubectl -n litellm-prod patch secret litellm-secrets --type merge \
  -p '{"stringData":{"CORP_LITELLM_KEY":"sk-<new key>"}}'
kubectl -n litellm-prod rollout restart deploy/litellm
kubectl -n litellm-prod rollout status deploy/litellm
```

- **AWS access key (every 90 days):** create a second access key for the IAM user, patch
  `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, restart, run the smoke test, then
  deactivate and delete the old key in IAM.
- **Bedrock API key (test):** generate a new one before the old one expires, patch
  `AWS_BEARER_TOKEN_BEDROCK`, restart.
- **Corporate LiteLLM key:** patch `CORP_LITELLM_KEY`, restart.
- **Master key:** patch `LITELLM_MASTER_KEY` (must start with `sk-`), restart. Users' keys
  keep working.
- **`LITELLM_SALT_KEY`: never change it.** It encrypts credentials stored in the database.
  Changing it makes them unreadable.
- **Postgres password:** change it in Postgres first
  (`ALTER USER litellm PASSWORD '...'`), then patch both `litellm-postgres` and the
  password inside `DATABASE_URL` in `litellm-secrets`, then restart.

## Troubleshooting

| Symptom | Look at |
| --- | --- |
| Gateway pods not ready | `kubectl -n litellm-prod logs deploy/litellm`. Is the database step for this release complete? |
| Migration Job fails | `kubectl -n litellm-prod logs job/litellm-migrate-<tag>`. Postgres running? `DATABASE_URL` correct? |
| `bedrock/...` errors, `corp/...` works | AWS credential, model access in us-east-1, egress to Bedrock (NetworkPolicy CIDR, proxy) |
| `corp/...` errors | `CORP_LITELLM_URL` / `CORP_LITELLM_KEY`, the corporate model names in `config.yaml`, NetworkPolicy CIDR/port |
| TLS errors to an upstream | Company CA: enable `proxy-ca-patch.yaml` (rollout.md step 4) |
