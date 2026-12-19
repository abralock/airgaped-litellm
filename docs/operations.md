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
| `default_internal_user_params` | `user_role: internal_user` | New users' role. No spending limit |
| `default_key_generate_params` | `duration: 30d` | Applied to keys created without an expiry |
| `upperbound_key_generate_params` | `duration: 30d` | The longest any key may last |

There are no budgets: spend is still recorded per key and per user (**Usage** in the UI),
and the [shared-key report](#shared-keys) watches for misused keys. To cap spend again,
add `max_budget` (USD) and `budget_duration` to `default_internal_user_params`, and
`max_budget` to the two key settings, then set limits on existing users and keys in the UI.

LiteLLM applies the upper bound to admins too. The `litellm-key-expiry` job (every 10
minutes) also makes sure no key expires more than 30 days from now, including keys
created before the limit was lowered and keys LiteLLM creates without an expiry. To change that, edit the interval in
`deploy/base/key-expiry.yaml` together with `duration` above.

Spend is estimated from LiteLLM's bundled price list. The image doesn't download price
updates (that would need internet), so new models may show zero cost until you upgrade
LiteLLM.

After editing `config.yaml`, apply the overlay again. The ConfigMap's name changes with its
content, so the pods restart with the new config automatically.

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
version with the next revision: `v1.110.3-r7`.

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

## Shared keys

A key works for anyone who has it, so the gateway can't stop people sharing keys, but it
can notice. LiteLLM records the client address of every call. Every night at 03:00 UTC
the `litellm-key-sharing` job lists keys used from 3 or more addresses in the last 7
days, one line per key:

```
possible shared key: build-scripts owner=jane@example.com addresses=4 [10.1.2.3 10.1.7.9 10.4.0.2 10.4.0.8]
key-sharing report: 1 key(s) used from 3 or more addresses in the last 7 days
```

A line for `(unknown key: master, deleted or invalid)` means calls with a key the gateway
doesn't know: the master key, a deleted key, or a mistyped or guessed one (LiteLLM logs
refused calls too). From several addresses, check whether the master key has leaked, or
whether someone is trying keys.

Read the latest report:

```sh
kubectl -n litellm-prod get jobs -l app.kubernetes.io/name=litellm-key-sharing
kubectl -n litellm-prod logs job/<latest litellm-key-sharing job>
```

Run it now with
`kubectl -n litellm-prod create job --from=cronjob/litellm-key-sharing sharing-manual-$(date +%s)`.
If your log platform collects pod logs, alert on lines starting `possible shared key:`.

A listed key isn't proof of sharing: laptops change address between office, VPN and
home, and one person may use several machines. Ask the owner first. If the key is
shared, delete it in the UI (**Virtual Keys**), and invite the other people as users of
their own. Change the window and threshold with `DAYS` and `MIN_ADDRESSES` in
`deploy/base/key-sharing.yaml`.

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
