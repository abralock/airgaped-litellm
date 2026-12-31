#!/usr/bin/env bash
# End-to-end test of the Kubernetes manifests on a throwaway kind cluster:
# secrets (as docs/rollout.md creates them) -> database step -> gateway -> smoke test ->
# key expiry -> key-sharing report -> weekly limits -> backup.
# Usage: ci/kind-e2e.sh   (IMAGE=... to test another tag; KEEP_CLUSTER=1 to keep it)
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cluster=airgaped-litellm-e2e
ns=litellm-e2e
image="${IMAGE:-airgaped-litellm:ci}"
k=(kubectl --context "kind-$cluster" -n "$ns")
pf_pid=""
# shellcheck disable=SC1091
source "$root/versions.env"

cleanup() {
  local code=$?
  [ -n "$pf_pid" ] && kill "$pf_pid" 2>/dev/null || true
  if [ "$code" -ne 0 ]; then
    echo "--- e2e failed; diagnostics"
    "${k[@]}" get pods,jobs,pvc -o wide 2>/dev/null || true
    "${k[@]}" get events --sort-by=.lastTimestamp 2>/dev/null | tail -30 || true
    for pod in $("${k[@]}" get pods -o name 2>/dev/null); do
      echo "--- logs $pod"; "${k[@]}" logs "$pod" --all-containers --tail=40 2>/dev/null || true
    done
  fi
  if [ "${KEEP_CLUSTER:-0}" != 1 ]; then kind delete cluster --name "$cluster" >/dev/null 2>&1 || true; fi
  exit "$code"
}
trap cleanup EXIT

step() { echo "=== $*"; }

step "cluster"
kind delete cluster --name "$cluster" >/dev/null 2>&1 || true
kind create cluster --name "$cluster" --wait 120s
docker pull -q "$POSTGRES_UPSTREAM" >/dev/null
docker tag "$POSTGRES_UPSTREAM" e2e/postgres:pinned
if [ "$image" != airgaped-litellm:ci ]; then docker tag "$image" airgaped-litellm:ci; fi
# Save single-platform archives: `kind load docker-image` fails on multi-platform
# images in Docker's containerd image store.
case "$(docker info --format '{{.Architecture}}')" in
  aarch64|arm64) platform=linux/arm64 ;; *) platform=linux/amd64 ;;
esac
archives="$(mktemp -d)"
for img in airgaped-litellm:ci e2e/postgres:pinned; do
  docker save --platform "$platform" -o "$archives/image.tar" "$img"
  kind load image-archive --name "$cluster" "$archives/image.tar"
done
rm -rf "$archives"

step "namespace and secrets (same commands as docs/rollout.md, fake values)"
kubectl --context "kind-$cluster" create namespace "$ns"
pg_password=e2e-postgres-password
"${k[@]}" create secret generic litellm-postgres --from-literal=POSTGRES_PASSWORD="$pg_password"
"${k[@]}" create secret generic litellm-secrets \
  --from-literal=LITELLM_MASTER_KEY=sk-e2e-master \
  --from-literal=LITELLM_SALT_KEY=sk-e2e-salt-0123456789 \
  --from-literal=DATABASE_URL="postgresql://litellm:$pg_password@litellm-postgres:5432/litellm" \
  --from-literal=CORP_LITELLM_URL=http://mock:8080 \
  --from-literal=CORP_LITELLM_KEY=sk-corp-test \
  --from-literal=AWS_BEARER_TOKEN_BEDROCK=ABSK-test-only \
  --from-literal=AWS_BEDROCK_RUNTIME_ENDPOINT=http://mock:8080
"${k[@]}" create configmap mock-upstream --from-file=mock_upstream.py="$root/ci/mock_upstream.py"

step "database step: Postgres + migrations"
kubectl --context "kind-$cluster" apply -k "$root/ci/kind/migrate"
"${k[@]}" wait --for=condition=complete job/litellm-migrate --timeout=600s

step "gateway"
kubectl --context "kind-$cluster" apply -k "$root/ci/kind"
"${k[@]}" rollout status deploy/litellm --timeout=600s
"${k[@]}" rollout status deploy/mock --timeout=120s

step "smoke test"
"${k[@]}" port-forward svc/litellm 14000:4000 >/dev/null 2>&1 &
pf_pid=$!
for _ in $(seq 30); do
  curl -fsS http://127.0.0.1:14000/health/liveliness >/dev/null 2>&1 && break; sleep 1
done
out="$(LITELLM_MASTER_KEY=sk-e2e-master python3 "$root/scripts/smoke_test.py" --base-url http://127.0.0.1:14000)"
echo "$out"
[ "$(grep -c '^PASS ' <<<"$out")" -eq 5 ] || { echo "FAIL expected 5 PASS lines"; exit 1; }

step "every key gets an expiry (litellm-key-expiry job)"
state="$(mktemp)"
LITELLM_MASTER_KEY=sk-e2e-master python3 "$root/ci/expiry_check.py" make --base-url http://127.0.0.1:14000 --state "$state"
"${k[@]}" exec litellm-postgres-0 -- psql -v ON_ERROR_STOP=1 -U litellm -d litellm -c \
  "UPDATE \"LiteLLM_VerificationToken\" SET expires = now() + interval '90 days' WHERE key_alias = 'e2e-from-r2'"
"${k[@]}" create job --from=cronjob/litellm-key-expiry expiry-now
"${k[@]}" wait --for=condition=complete job/expiry-now --timeout=300s
"${k[@]}" logs job/expiry-now
LITELLM_MASTER_KEY=sk-e2e-master python3 "$root/ci/expiry_check.py" verify --base-url http://127.0.0.1:14000 --state "$state"
rm -f "$state"

step "key-sharing report flags shared keys, shared users and users with too many keys (litellm-key-sharing job)"
LITELLM_MASTER_KEY=sk-e2e-master python3 "$root/ci/key_sharing_check.py" --base-url http://127.0.0.1:14000
report=""
# Spend logs are written in batches, so allow a few runs for the calls to show up.
for attempt in 1 2 3 4 5 6; do
  "${k[@]}" create job --from=cronjob/litellm-key-sharing "sharing-$attempt" >/dev/null
  "${k[@]}" wait --for=condition=complete "job/sharing-$attempt" --timeout=120s
  report="$("${k[@]}" logs "job/sharing-$attempt")"
  grep -q '^possible shared key: e2e-shared ' <<<"$report" \
    && grep -q '^possible shared key: (unknown key' <<<"$report" \
    && grep -q '^possible shared user: spread-keys-owner@example.com ' <<<"$report" \
    && grep -q '^possible shared user: deleted-keys-owner@example.com ' <<<"$report" && break
  sleep 10
done
echo "$report"
grep -q '^possible shared key: e2e-shared owner=shared-key-owner@example.com addresses=3 \[198.51.100.1 198.51.100.2 198.51.100.3\]$' <<<"$report" \
  || { echo "FAIL the shared key was not reported with its three addresses"; exit 1; }
if grep -q 'e2e-single' <<<"$report"; then echo "FAIL a key used from one address was reported"; exit 1; fi
grep -q '^possible shared key: (unknown key: master, deleted or invalid) owner=unknown addresses=3 \[198.51.100.21 198.51.100.22 198.51.100.23\]$' <<<"$report" \
  || { echo "FAIL calls with a never-issued key were not reported as an unknown key"; exit 1; }
grep -q '^key-sharing report: 3 key(s) used from 3 or more addresses in the last 7 days$' <<<"$report" \
  || { echo "FAIL unexpected report summary"; exit 1; }
grep -q '^possible shared user: spread-keys-owner@example.com keys=3 addresses=3 \[198.51.100.31 198.51.100.32 198.51.100.33\]$' <<<"$report" \
  || { echo "FAIL a user whose keys were used from three addresses was not reported"; exit 1; }
grep -q '^possible shared user: shared-key-owner@example.com keys=2 addresses=4 \[198.51.100.1 198.51.100.2 198.51.100.3 198.51.100.9\]$' <<<"$report" \
  || { echo "FAIL the shared key's owner was not reported as a shared user"; exit 1; }
if grep -q 'possible shared key: e2e-spread' <<<"$report"; then echo "FAIL a key used from one address was reported"; exit 1; fi
grep -q '^too many keys: many-keys-owner@example.com active_keys=6$' <<<"$report" \
  || { echo "FAIL a user with six keys was not reported"; exit 1; }
if grep -q 'five-keys-owner' <<<"$report"; then echo "FAIL a user with five usable keys was reported"; exit 1; fi
# Keys deleted before the report runs are still reported, with their name and owner.
grep -q '^possible shared key: e2e-deleted-shared owner=deleted-keys-owner@example.com addresses=3 \[198.51.100.41 198.51.100.42 198.51.100.43\]$' <<<"$report" \
  || { echo "FAIL a deleted key used from three addresses was not reported by name"; exit 1; }
grep -q '^possible shared user: deleted-keys-owner@example.com keys=2 addresses=4 \[198.51.100.41 198.51.100.42 198.51.100.43 198.51.100.44\]$' <<<"$report" \
  || { echo "FAIL a user who deleted their keys was not reported"; exit 1; }
grep -q '^key-sharing report: 3 user(s) whose keys together were used from 3 or more addresses in the last 7 days$' <<<"$report" \
  || { echo "FAIL unexpected shared-user summary"; exit 1; }
grep -q '^key-sharing report: 1 user(s) with more than 5 active keys$' <<<"$report" \
  || { echo "FAIL unexpected key-count summary"; exit 1; }

step "everyone gets one weekly limit, resetting Monday 00:00 Taiwan time (litellm-weekly-limits job)"
state="$(mktemp)"
LITELLM_MASTER_KEY=sk-e2e-master python3 "$root/ci/weekly_limits_check.py" make --base-url http://127.0.0.1:14000 --state "$state"
# limit-old stands for a user created before r8: no limit, no weekly period.
"${k[@]}" exec litellm-postgres-0 -- psql -v ON_ERROR_STOP=1 -U litellm -d litellm -c \
  "UPDATE \"LiteLLM_UserTable\" SET max_budget = NULL, budget_duration = NULL, budget_reset_at = NULL WHERE user_id = 'limit-old'"
"${k[@]}" create job --from=cronjob/litellm-weekly-limits limits-now
"${k[@]}" wait --for=condition=complete job/limits-now --timeout=300s
limits="$("${k[@]}" logs job/limits-now)"
echo "$limits"
grep -q '^weekly limit: limit-team@example.com 500 -> 1000 (team E2E Big Team)$' <<<"$limits" \
  || { echo "FAIL a member of a team with weekly_limit_usd 1000 was not raised to 1000"; exit 1; }
grep -q '^weekly limit: limit-person@example.com 500 -> 1e-05 (person)$' <<<"$limits" \
  || grep -q '^weekly limit: limit-person@example.com 500 -> 0.00001 (person)$' <<<"$limits" \
  || { echo "FAIL a person's own weekly_limit_usd was not applied"; exit 1; }
grep -q '^weekly limit: limit-old@example.com none -> 500 (default)$' <<<"$limits" \
  || { echo "FAIL a user without a limit did not get the default"; exit 1; }
if grep -q 'limit-default@' <<<"$limits"; then echo "FAIL a user already at the default was changed"; exit 1; fi
LITELLM_MASTER_KEY=sk-e2e-master python3 "$root/ci/weekly_limits_check.py" verify --base-url http://127.0.0.1:14000 --state "$state"
rm -f "$state"
"${k[@]}" create job --from=cronjob/litellm-weekly-limits limits-again
"${k[@]}" wait --for=condition=complete job/limits-again --timeout=300s
again="$("${k[@]}" logs job/limits-again)"
echo "$again"
grep -q '^weekly-limits: 0 change(s); default 500 USD a week, resets Monday 00:00 Asia/Taipei$' <<<"$again" \
  || { echo "FAIL a second run changed limits again"; exit 1; }

step "backup and restore check"
"${k[@]}" create job --from=cronjob/litellm-backup backup-now
"${k[@]}" wait --for=condition=complete job/backup-now --timeout=300s
# Run the check as a Job and read its logs (kubectl run -i can miss short-lived output).
"${k[@]}" apply -f - <<'EOF'
apiVersion: batch/v1
kind: Job
metadata:
  name: backup-check
spec:
  backoffLimit: 0
  template:
    spec:
      restartPolicy: Never
      securityContext:
        runAsNonRoot: true
        runAsUser: 70
      containers:
        - name: backup-check
          image: e2e/postgres:pinned
          command:
            - /bin/sh
            - -ec
            - |
              f="$(ls /backups/*.dump | tail -1)"
              echo "checking $f"
              pg_restore --list "$f" > /tmp/toc
              grep -q LiteLLM_VerificationToken /tmp/toc && echo RESTORABLE
          volumeMounts:
            - name: backups
              mountPath: /backups
      volumes:
        - name: backups
          persistentVolumeClaim:
            claimName: litellm-backups
EOF
"${k[@]}" wait --for=condition=complete job/backup-check --timeout=120s || true
check="$("${k[@]}" logs job/backup-check)"
echo "$check"
grep -q RESTORABLE <<<"$check" || { echo "FAIL backup is not restorable"; exit 1; }

echo "KIND E2E: PASS"
