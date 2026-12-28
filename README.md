# netflow-sentry

[![CI](https://github.com/DhruvGandhi31/Network-Flow-monitoring-Pipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/DhruvGandhi31/Network-Flow-monitoring-Pipeline/actions/workflows/ci.yml)

See what every machine on your network is talking to, in one place.

A small agent on each host reports its network connections to a central
collector over gRPC. The collector turns them into Prometheus metrics, flags
unusual activity per host, and can archive the raw records to Google Cloud
Storage. A Grafana dashboard and alert rules are included.

![Grafana dashboard with three agents, showing a connection spike flagged as an anomaly](docs/images/dashboard.png)

## How it works

```mermaid
flowchart LR
    subgraph hosts[Monitored hosts]
        A1[Agent]
        A2[Agent]
    end
    A1 -->|FlowBatch over gRPC| C[Collector]
    A2 -->|FlowBatch over gRPC| C
    P[Prometheus] -->|scrapes /metrics| C
    G[Grafana] -->|PromQL| P
    C -.->|optional: gzipped NDJSON| S[(Cloud Storage)]
```

- **One long-lived stream per agent.** Batches go up and acknowledgements come
  back on the same bidirectional gRPC call. Agents reconnect with exponential
  backoff when the collector restarts.
- **Two capture modes.** The default reads the OS connection table, so it needs
  no special privileges. `pcap` mode counts real bytes and packets per flow.
- **Anomaly detection.** Each agent gets its own moving baseline of connections
  per batch. Batches far outside it raise a metric and a Prometheus alert.
- **Archival that can't stall ingest.** Records are buffered in memory and
  uploaded in the background. The buffer is capped, and anything dropped is
  counted.

## Quick start

You need Docker with Compose.

```bash
git clone https://github.com/DhruvGandhi31/Network-Flow-monitoring-Pipeline.git
cd Network-Flow-monitoring-Pipeline/deploy
docker compose up --build -d
```

| What | Where |
|---|---|
| Dashboard | http://localhost:3000/d/netflow-sentry-overview (no login; `admin` / `admin` to edit) |
| Prometheus and alerts | http://localhost:9090/alerts |
| Raw metrics | http://localhost:9100/metrics |

The bundled agent runs in a container, so it only sees that container's own
connections (about 3). To see something interesting, monitor your machine too.

Stop everything with `docker compose down`.

## Monitor a real host

Run the agent directly on the machine. It needs Python 3.11 or newer. From the
repository root:

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"
python scripts/generate_proto.py     # generates the gRPC code, which isn't committed

export COLLECTOR_ADDRESS=localhost:50051   # PowerShell: $env:COLLECTOR_ADDRESS = "localhost:50051"
python -m netflow_sentry.agent.main
```

On another machine, use the collector's address instead of `localhost`. Without
admin or root rights, some connections or process names of other users may be
missing.

### Measuring traffic volume

`pcap` mode adds bytes and packets, sent and received, per flow:

```bash
pip install -e ".[pcap]"
CAPTURE_MODE=pcap python -m netflow_sentry.agent.main
```

- **Linux:** needs libpcap, and root or `CAP_NET_RAW`.
- **Windows:** needs [Npcap](https://npcap.com).
- **Docker:** add `--user 0 -e CAPTURE_MODE=pcap` when running the agent image.

Packets are counted and discarded; their contents are never stored or sent. The
agent captures one interface, and logs a warning if it can't keep up with the
traffic. Set `PCAP_INTERFACE` or `PCAP_FILTER` to choose what it looks at.

## Configuration

Everything is an environment variable. The ones you are most likely to change:

| Variable | Used by | Default | Meaning |
|---|---|---|---|
| `COLLECTOR_ADDRESS` | agent | `localhost:50051` | Where to send flows |
| `AGENT_ID` | agent | hostname | Name shown in metrics and the dashboard. Keep it unique |
| `BATCH_FLUSH_SECONDS` | agent | `5` | How often a batch is sent |
| `CAPTURE_INTERVAL_SECONDS` | agent | `5` | How often connections are sampled. Set it below `BATCH_FLUSH_SECONDS` to catch short-lived ones |
| `CAPTURE_MODE` | agent | `snapshot` | `snapshot` or `pcap` |
| `ANOMALY_THRESHOLD` | collector | `4` | Standard deviations from the baseline that count as an anomaly. `0` turns detection off |
| `ARCHIVE_BUCKET` | collector | *(off)* | GCS bucket for raw records |
| `ARCHIVE_LOCAL_DIR` | collector | *(off)* | Archive to a local directory instead |

The full list is in [docs/configuration.md](docs/configuration.md).

## Deploying to Google Cloud

The collector can run on GKE Autopilot, with archival to Cloud Storage:

1. [`infra/terraform`](infra/terraform/README.md) creates the image registry,
   bucket, identities and, only if you opt in, the cluster. No service-account
   keys are created.
2. [`deploy/k8s`](deploy/k8s/README.md) has the Kubernetes manifests.
3. [`deploy.yml`](.github/workflows/deploy.yml) builds, pushes and deploys after
   CI passes on `main`. It does nothing until its repository variables are set.

The cluster and load balancer cost money while they exist.

> **Not yet run on Google Cloud.** The manifests have been deployed to a local
> k3s cluster and archival has been tested against a GCS emulator. The Terraform
> has been planned but not applied, and the deploy workflow has never run.

## Limitations

- **No TLS or authentication** between agents and the collector. Keep the gRPC
  port on a trusted network. The Kubernetes setup only admits an address range
  you choose.
- **One collector.** Metrics live in its memory, so it can't be scaled out as is.
- **No replay.** A batch in flight when a connection breaks is lost.
- **Alerts aren't delivered anywhere** until you add an Alertmanager. They do
  show in Prometheus.

## Development

```bash
pip install -e ".[dev,pcap]"
python scripts/generate_proto.py     # again after any change to proto/flow.proto
pytest
ruff check src tests
```

```
proto/                  gRPC service and message definitions
src/netflow_sentry/
  agent/                capture modes and the streaming client
  collector/            gRPC server, metrics, anomaly detection, archival
  common/               configuration
deploy/                 Compose stack, Prometheus, Grafana, Kubernetes
docker/                 one Dockerfile per service
infra/terraform/        Google Cloud infrastructure
docs/                   design notes and reference
```

[docs/](docs/README.md) covers the design decisions, protocol, metrics and a log
of what has been tested and how.

## License

[MIT](LICENSE)
