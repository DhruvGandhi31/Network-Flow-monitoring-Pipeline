# Deployment

## Dockerfiles

`docker/collector.Dockerfile` and `docker/agent.Dockerfile` follow the same two
stages, both on `python:3.12-slim`:

1. **Build**: install dependencies into a virtual environment (before copying
   code, so that layer stays cached), generate the gRPC stubs, install the
   package. The stubs are always generated here, never copied in.
2. **Runtime**: copy only the virtual environment, check that the service
   imports, and run as UID 10001.

The agent image also has libpcap and scapy for pcap mode, which must be run as
root (`--user 0`). The collector image has the GCS client.

`.dockerignore` is an allowlist, so local files such as `.venv`, Terraform
providers and `*.tfvars` never reach the build context.

## `deploy/docker-compose.yml`

Four services on one default bridge network (`deploy_default`), addressed by
Compose's embedded DNS using the service name as hostname:

| Service | Image | Ports (host:container) | Notes |
|---|---|---|---|
| `collector` | built from `docker/collector.Dockerfile` | `50051`, and `9100` on localhost only | `GRPC_PORT`/`METRICS_PORT` set explicitly (matches defaults, but explicit for clarity) |
| `agent` | built from `docker/agent.Dockerfile` | *(none)* | starts once the collector is healthy; `COLLECTOR_ADDRESS=collector:50051`; `AGENT_ID=agent-local-1`; 5s flush interval |
| `prometheus` | `prom/prometheus` (pinned) | `9090` on localhost only | mounts `prometheus/` (config and alert rules) read-only |
| `grafana` | `grafana/grafana` (pinned) | `3000` on localhost only | mounts `grafana/provisioning` and `grafana/dashboards` read-only; anonymous viewer access enabled |

The collector has a health check on `/metrics`, and the agent waits for it. That
only avoids a noisy first connection attempt: the agent retries by itself
whenever the collector is unavailable.

**Note on what the agent container can see**: because it's an unprivileged
container on its own network namespace, `psutil.net_connections()` inside it
only returns that container's own connections (its loopback + its outbound
gRPC connection to the collector) — typically ~3 records per batch. This is
correct, expected container isolation, not a bug. To monitor the actual
Windows/Linux host's real traffic, run the agent as a bare process on the
host instead of inside Compose (see root `README.md`).

## CI — `.github/workflows/ci.yml`

Triggers on push/PR to `main`. Four jobs:

1. **`test`** (ubuntu-latest): checkout → `actions/setup-python@v5` (3.12) →
   `pip install -r requirements.txt` + `pip install -e ".[dev,pcap]"` → **regenerate
   proto stubs** (`python scripts/generate_proto.py` — CI does not rely on
   any committed generated code, consistent with the gitignore policy) →
   `ruff check src tests` → `pytest -v`.
2. **`terraform`** (independent of `test`, runs in parallel; working directory
   `infra/terraform`): `hashicorp/setup-terraform@v3` (1.9.8) → `terraform fmt
   -check -recursive` → `terraform init -backend=false` → `terraform validate`.
   Needs no GCP credentials — it checks syntax, formatting, and provider
   schema only; it never plans or applies.
3. **`manifests`**: renders the Kustomize output and checks it with kubeconform,
   validates the Compose file, and runs `promtool` on the Prometheus config and
   alert rules.
4. **`build-images`** (`needs: test`): builds both images. Nothing is pushed.

## Deploy — `.github/workflows/deploy.yml`

Runs after CI succeeds for a push to `main`, or by hand. `push-images` builds and
pushes both images to Artifact Registry, tagged with the commit CI tested.
`deploy` then fills in `deploy/k8s/settings.yaml`
(`scripts/render_k8s_settings.sh`), applies the manifests, and waits for the
rollout.

Each job is skipped until its repository variables exist; they are listed at the
top of the file and come from `terraform output`. This also makes it safe to
destroy the cluster: clear `GKE_CLUSTER` and pushes to `main` only publish
images. GitHub authenticates with its OIDC token, so no key is stored.

First successful run: 2026-12-31, in about a minute and a half. For setting it up, see
[gcp-deployment-guide.md](gcp-deployment-guide.md).

## Running it

```bash
cd deploy
docker compose up --build -d     # requires Docker Desktop's daemon running
docker compose ps                # confirm all 4 containers are Up, not restarting
docker compose logs collector    # confirm "agent stream opened"
docker compose logs agent        # confirm "ack: success=True"
docker compose down              # tear down when finished
```

## Kubernetes — `deploy/k8s/`

Manifests for running the collector on GKE Autopilot: namespace, a Workload
Identity-annotated service account, a hardened single-replica Deployment, a
`LoadBalancer` Service for agent gRPC traffic (restricted to
`loadBalancerSourceRanges`, since the endpoint has no TLS/auth yet), and a
cluster-internal Service for `/metrics`. Per-project values (image, GCP
service account, bucket, agent source range) live in one Kustomize settings
file, filled from `terraform output`. Apply with `kubectl apply -k deploy/k8s`.
See `deploy/k8s/README.md` for the deploy/teardown steps, design notes, and
what has been verified. For the whole process from an empty account, see
[gcp-deployment-guide.md](gcp-deployment-guide.md).
