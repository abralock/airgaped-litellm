# airgaped-litellm

A [LiteLLM](https://github.com/BerriAI/litellm) gateway packaged for an air-gapped
Kubernetes cluster. People log in to LiteLLM's web UI, create their own API key
(`sk-...`), and call models through one OpenAI-compatible address. Nobody but the gateway
holds AWS or upstream credentials.

The gateway reaches models two ways:

| Model names | Backend | Credential (in a Kubernetes Secret) |
| --- | --- | --- |
| `bedrock/claude-sonnet`, `bedrock/claude-haiku`, `bedrock/deepseek` | AWS Bedrock, us-east-1 | IAM access key (production) or Bedrock API key (testing) |
| `corp/claude-sonnet`, `corp/claude-haiku` | Your corporate LiteLLM | Its `sk-...` key |

If a Claude call to Bedrock fails, the same request is retried through the `corp/` twin.
`bedrock/deepseek` (DeepSeek V3.2, the cheapest) has no twin and no fallback.

> **Shared upstream key.** Every user's `corp/` traffic reaches the corporate LiteLLM under
> the single key in `CORP_LITELLM_KEY` and counts against its budget. Make sure your
> company allows this, or ask for a key issued to this service.

## What's in a release

| Artifact | Where |
| --- | --- |
| Gateway image (official LiteLLM non-root image + offline settings) | `ghcr.io/abralock/airgaped-litellm:<tag>` |
| Postgres image (pinned upstream, copied unchanged) | `ghcr.io/abralock/airgaped-litellm-postgres:<tag>` |
| Kubernetes manifests with those images pinned by digest | `airgaped-litellm-deploy-<tag>.tar.gz` on the GitHub release |

Both images are `linux/amd64` and `linux/arm64`. Tags are `v<litellm-version>-r<N>`, for
example `v1.110.3-r1`.

The image sets `LITELLM_OFFLINE_MODE=true`, `LITELLM_TELEMETRY_DISABLED=true` and
`LITELLM_LOCAL_MODEL_COST_MAP=True` and `CHECKPOINT_DISABLE=1`, so LiteLLM makes no requests of its own (price list
downloads, version checks, telemetry). CI proves this on every build by running the image
on a network with no route to the internet.

## Try it on your PC first

`local-test/` runs the published image and a Postgres with Docker on your own computer,
against real AWS Bedrock (this needs internet, unlike the real deployment):

```sh
cd local-test
cp .env.example .env      # add a Bedrock API key (ABSK...) and your own master/salt keys
docker compose up -d
LITELLM_MASTER_KEY=<your master key> python3 ../scripts/smoke_test.py --base-url http://localhost:4001
```

Then open http://localhost:4001/ui (user `admin`, password: your master key), create a key
and call the models as in [docs/users.md](docs/users.md). `docker compose down -v` removes
everything. The port is 4001, and it only listens on `127.0.0.1`.

**No working Bedrock account?** The local config also has `local/llama`, a free model
running on your PC through [Ollama](https://ollama.com). Install Ollama, run
`ollama pull llama3.2:1b`, and leave the Bedrock key in `.env` as the placeholder. It has a
made-up price ($1 per 1,000 tokens) so you can watch spend add up:

```sh
curl -s localhost:4001/v1/chat/completions -H "Authorization: Bearer sk-<your key>" \
  -H 'Content-Type: application/json' \
  -d '{"model":"local/llama","messages":[{"role":"user","content":"hi"}]}'
```

To test the shared-key report, call with a made-up `-H "X-Forwarded-For: 10.0.0.1"` (then
`.2`, `.3`): locally there's no ingress, so you can pretend to be different machines. Then
run the report's query against the local database, from the `local-test/` folder:

```sh
sed -n "/<<'SQL'/,/^ *SQL$/p" ../deploy/base/key-sharing.yaml | sed '1d;$d' | \
  docker compose exec -T postgres psql -U litellm -d litellm -At -v days=7 -v min_addresses=3 -v max_keys=5
```

`local/llama` exists only in `local-test/`; the Kubernetes config doesn't have it.

## Try it on Kubernetes on your PC

The same install as on the company cluster ([docs/rollout.md](docs/rollout.md)), on a
throwaway [kind](https://kind.sigs.k8s.io) cluster, using the release bundle and the
`test` overlay. It reuses the keys in `local-test/.env` (an IAM access key here; for a
Bedrock API key, replace the two `AWS_*` lines in step 3 with
`--from-literal=AWS_BEARER_TOKEN_BEDROCK="$AWS_BEARER_TOKEN_BEDROCK"`). Needs Docker, kind,
kubectl and the GitHub CLI. Run steps 1 to 5 in one terminal: later steps reuse the
variables.

### What kind is

[kind](https://kind.sigs.k8s.io) ("**K**ubernetes **in** **D**ocker") builds a complete,
real Kubernetes cluster inside a Docker container on your PC, so you can practise without
servers. A real cluster is several servers: a control plane (the "brain" that decides what
runs where) and machines that run your containers. kind fakes the servers: each one is a
Docker container.

```
Your PC
└─ Docker
   ├─ container: litellm-local-control-plane   ← kind made this; it IS the whole "server":
   │    ├─ the Kubernetes brain (API, scheduler, …)
   │    └─ your pods: litellm, litellm-postgres-0, CronJobs…   (containers inside a container)
   │
   └─ container: <other>-control-plane          ← any other kind cluster: completely separate
```

That's why `kind create cluster` takes about a minute and `kind delete cluster` wipes
everything at once: it starts and removes one Docker container.

| | What it is | Where it runs | Cost |
| --- | --- | --- | --- |
| Docker Compose (`local-test/`) | Runs containers; not Kubernetes | Your PC | Free |
| **kind** | Real Kubernetes; the servers are Docker containers | Your PC | Free |
| k3s | Real Kubernetes, small enough for one server | One Linux server, e.g. an EC2 instance | A small EC2 instance |
| Amazon EKS | Real Kubernetes, managed by AWS | AWS | Cluster fee plus servers, load balancer, NAT |
| Your company's cluster | Real Kubernetes, run by your company | Company servers | — |
| k9s | Not a cluster: a terminal screen for looking at and managing any of the above | Your terminal | Free |

The same YAML files and `kubectl` commands work on kind as on the company cluster, so an
install practised here is the one you'll do there. kind is for practice and testing only:
it lives on your PC, nobody else can reach it, and it's gone when you delete it. This
repository's CI uses it the same way (`ci/kind-e2e.sh`): a throwaway cluster on every
change, tested, then deleted.

**1. Get the release bundle and check it.** Start inside your clone of this repository,
so `REPO` finds `local-test/.env`:

```sh
TAG=v1.110.3-r7; NS=litellm-test
REPO="$(git rev-parse --show-toplevel)"   # this repository
mkdir ~/litellm-k8s && cd ~/litellm-k8s
gh release download $TAG -R abralock/airgaped-litellm -p "airgaped-litellm-deploy-$TAG.tar.gz*"
shasum -a 256 -c airgaped-litellm-deploy-$TAG.tar.gz.sha256     # must say OK
tar -xzf airgaped-litellm-deploy-$TAG.tar.gz                    # creates deploy/ and scripts/
```

**2. Fill in the placeholders and create the cluster.** On a PC the images come straight
from ghcr.io (no Harbor), Bedrock is allowed to any HTTPS address, and the ingress and
corporate LiteLLM get dummy values. (`sed -i ''` is for macOS; on Linux use `sed -i`.)

```sh
grep -rl REPLACE_ME deploy | xargs sed -i '' \
  -e 's#REPLACE_ME_HARBOR#ghcr.io/abralock#' \
  -e 's#REPLACE_ME_HOSTNAME#litellm.localhost#' \
  -e 's#REPLACE_ME_INGRESS_CLASS#nginx#' \
  -e 's#REPLACE_ME_TLS_SECRET#litellm-tls#' \
  -e 's#REPLACE_ME_INGRESS_NAMESPACE#ingress-nginx#' \
  -e 's#REPLACE_ME_BEDROCK_EGRESS_CIDR#0.0.0.0/0#' \
  -e 's#REPLACE_ME_CORP_LITELLM_CIDR#192.0.2.0/24#' \
  -e 's#REPLACE_ME_CORP_MODEL_SONNET#none#' \
  -e 's#REPLACE_ME_CORP_MODEL_HAIKU#none#'

# Both must print nothing:
kubectl kustomize deploy/overlays/test | grep -n REPLACE_ME
kubectl kustomize deploy/overlays/test/migrate | grep -n REPLACE_ME

kind create cluster --name litellm-local
```

**3. Namespace and Secrets**, with the keys read from `local-test/.env`:

```sh
kubectl create namespace $NS
set -a; . "$REPO/local-test/.env"; set +a
: "${LITELLM_MASTER_KEY:?not loaded: check REPO and local-test/.env}"
PG_PASSWORD="$(openssl rand -hex 24)"

kubectl -n $NS create secret generic litellm-postgres \
  --from-literal=POSTGRES_PASSWORD="$PG_PASSWORD"

kubectl -n $NS create secret generic litellm-secrets \
  --from-literal=LITELLM_MASTER_KEY="$LITELLM_MASTER_KEY" \
  --from-literal=LITELLM_SALT_KEY="$LITELLM_SALT_KEY" \
  --from-literal=DATABASE_URL="postgresql://litellm:$PG_PASSWORD@litellm-postgres:5432/litellm" \
  --from-literal=CORP_LITELLM_URL="https://corp.invalid" \
  --from-literal=CORP_LITELLM_KEY="sk-none" \
  --from-literal=AWS_ACCESS_KEY_ID="$AWS_ACCESS_KEY_ID" \
  --from-literal=AWS_SECRET_ACCESS_KEY="$AWS_SECRET_ACCESS_KEY"
```

**4. Database step** (Postgres and migrations). A warning that the Job name "must not
contain dots" is harmless.

```sh
kubectl apply -k deploy/overlays/test/migrate
kubectl -n $NS wait --for=condition=complete job/litellm-migrate-$TAG --timeout=15m
```

**5. Gateway.** Expect `litellm` and `litellm-postgres-0` Running, the migrate pod
Completed, and three CronJobs (backup, key expiry, key sharing).

```sh
kubectl apply -k deploy/overlays/test
kubectl -n $NS rollout status deploy/litellm --timeout=10m
kubectl -n $NS get pods,cronjobs
```

**6. Reach it.** kind has no ingress controller, so the Ingress does nothing; use a
port-forward, in a second terminal left open (port 4002, so it doesn't clash with
`local-test/` on 4001):

```sh
kubectl -n litellm-test port-forward svc/litellm 4002:4000
```

**7. Smoke test**, back in the first terminal:

```sh
python3 scripts/smoke_test.py --base-url http://localhost:4002
```

The `bedrock/` models pass if your AWS account can call them. The `corp/` models fail
here: there is no corporate LiteLLM.

**8. Use it.** Open http://localhost:4002/ui (user `admin`, password: the master key from
`.env`), create a key and call the models as in [docs/users.md](docs/users.md), on port
4002.

To change the config, edit `deploy/base/config.yaml` and run
`kubectl apply -k deploy/overlays/test` again; the pods restart on their own.

**9. Clean up.** Stop the port-forward with Ctrl-C, then:

```sh
kind delete cluster --name litellm-local      # pods, Postgres data, Secrets and keys go with it
kubectl config get-contexts                   # deleting leaves no current context:
kubectl config use-context <another context>  #   switch back if you have other clusters
unset LITELLM_MASTER_KEY LITELLM_SALT_KEY AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY PG_PASSWORD
rm -rf ~/litellm-k8s                          # optional: the unpacked bundle (no secrets in it)

kind get clusters                             # litellm-local is no longer listed
```

Docker keeps the kind node image (`kindest/node`) so the next cluster starts faster; remove
it with `docker image rm` once no kind cluster uses it. Starting again from step 1 gives
you a fresh database: log in and create new keys.

## How the Kubernetes setup works

Kubernetes runs containers, like Docker Compose, but you describe what you want in YAML
files and Kubernetes keeps it that way: it restarts what crashes and replaces what goes
missing. On kind, everything below runs inside the one Docker container
`litellm-local-control-plane` ([What kind is](#what-kind-is)).

```
Your PC
│
│  curl / browser → localhost:4002
│        │
│        │  kubectl port-forward (a tunnel from your PC into the cluster)
│        ▼
└─ Docker container "litellm-local-control-plane"  ← the whole Kubernetes cluster
   └─ namespace litellm-test   (keeps this app apart from anything else)
      │
      ├─ Service "litellm" :4000 ──► Pod litellm  (the gateway, from Deployment "litellm")
      │                                │  reads config.yaml   ← ConfigMap
      │                                │  reads keys          ← Secret "litellm-secrets"
      │                                │
      │                                ├──► Service "litellm-postgres" :5432 ──► Pod litellm-postgres-0
      │                                │      (user keys, spend logs)              └─ disk (PVC): data survives restarts
      │                                │
      │                                └──► internet ──► AWS Bedrock us-east-1
      │                                     (allowed by NetworkPolicy "litellm-egress-external")
      │
      ├─ Job      litellm-migrate-<tag>   ran once: created the database tables, then stopped
      ├─ CronJobs backup (02:00) · key-sharing report (03:00) · key expiry (every 10 min)
      └─ NetworkPolicies: firewall rules. The gateway may reach only Postgres, DNS, Bedrock and the corporate LiteLLM
```

| Thing | What it is | Here |
| --- | --- | --- |
| **Pod** | One running container; replaceable: if it dies, a new one starts | `litellm-…`, `litellm-postgres-0` |
| **Deployment** | "Keep N copies of this pod running" | the gateway: 1 copy in `test`, 2 in `prod` |
| **StatefulSet + PVC** | Like a Deployment, but with a fixed name and its own disk | Postgres, so its data stays put |
| **Service** | A stable name and port in front of pods that come and go | `litellm-postgres:5432` is the address in `DATABASE_URL` |
| **ConfigMap / Secret** | Files and settings handed to pods; Secrets for the sensitive ones | `config.yaml`; master key and AWS key |
| **Job / CronJob** | A task that runs once, or on a schedule | migrations; backup and reports |
| **NetworkPolicy** | A firewall between pods and to the outside | why Bedrock needs an egress range (`0.0.0.0/0` on a PC) |
| **Ingress** | The front door: a hostname and HTTPS from outside the cluster | does nothing on kind (no ingress controller): use a port-forward |

`kubectl apply -k deploy/overlays/test` combines the shared `deploy/base/` with the
`test` overlay's changes (that's kustomize) and sends the result to Kubernetes, which
creates whatever is missing. Apply again after changing `config.yaml` and Kubernetes
sees the difference and replaces the gateway pod. The database step comes first because
the gateway expects the tables to exist.

| | `local-test/` (Docker Compose) | Kubernetes |
| --- | --- | --- |
| How you run it | `docker compose up` | `kubectl apply`; Kubernetes keeps it running |
| If a container crashes | stays down unless a restart policy is set | restarted automatically |
| How you reach it | port 4001 directly | port-forward (PC) or Ingress (company) |
| Extras | none | nightly backup, key-sharing report, firewall rules |

On the company cluster the picture is the same, with three changes: an **Ingress**
replaces the port-forward (people use `https://<your hostname>`), the images come from
**Harbor** (the cluster can't reach ghcr.io), and the firewall rules use your network's
real address ranges instead of `0.0.0.0/0`.

To look around:

```sh
kubectl -n litellm-test get all                    # everything in the namespace
kubectl -n litellm-test logs deploy/litellm -f     # the gateway's live log
kubectl -n litellm-test delete pod -l app.kubernetes.io/name=litellm   # "crash" the gateway...
kubectl -n litellm-test get pods -w                # ...and watch Kubernetes start a new one
```

## Docs

- [docs/rollout.md](docs/rollout.md): AWS setup, importing images into Harbor, first install and upgrades.
- [docs/operations.md](docs/operations.md): upgrades, backups and restore, rotating keys, adding users.
- [docs/users.md](docs/users.md): for the people using the gateway: get a key, call a model.

## Repository

| Path | What it is |
| --- | --- |
| `Dockerfile` | The thin layer on `ghcr.io/berriai/litellm-non_root`, pinned by digest |
| `deploy/base/config.yaml` | Models, fallbacks, user and key limits |
| `deploy/base/`, `deploy/overlays/{test,prod}/` | Kustomize manifests; `migrate/` is the database step |
| `scripts/smoke_test.py` | Checks a running gateway: one call per model with a throwaway key |
| `ci/offline-test/` | Image test on a network with no internet, against a mock corporate LiteLLM and Bedrock |
| `ci/kind-e2e.sh` | Installs the manifests on a throwaway kind cluster and tests them end to end |

Run the tests locally (Docker, kind, kubectl and Python 3 needed):

```sh
docker build -t airgaped-litellm:ci .
tests/image_test.sh airgaped-litellm:ci
ci/offline-test/run.sh
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt && .venv/bin/pytest -q
ci/kind-e2e.sh
```

Not affiliated with BerriAI. LiteLLM is MIT-licensed; see its repository.
