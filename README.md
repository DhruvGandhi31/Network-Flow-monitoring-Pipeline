<div align="center">

# netflow-sentry

**See what every machine on your network is talking to, in one place.**

[![CI](https://img.shields.io/github/actions/workflow/status/DhruvGandhi31/Network-Flow-monitoring-Pipeline/ci.yml?branch=main&style=flat-square&logo=githubactions&logoColor=white&label=CI)](https://github.com/DhruvGandhi31/Network-Flow-monitoring-Pipeline/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![gRPC: bidirectional streaming](https://img.shields.io/badge/gRPC-bidirectional_streaming-244C5A?style=flat-square)](docs/protocol.md)
[![GKE Autopilot: tested](https://img.shields.io/badge/GKE_Autopilot-tested-4285F4?style=flat-square&logo=googlecloud&logoColor=white)](#tested-on-google-cloud)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square)](LICENSE)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://skillicons.dev/icons?i=py,docker,kubernetes,terraform,gcp,prometheus,grafana,githubactions&theme=dark">
  <img alt="Built with Python, Docker, Kubernetes, Terraform, Google Cloud, Prometheus, Grafana and GitHub Actions" src="https://skillicons.dev/icons?i=py,docker,kubernetes,terraform,gcp,prometheus,grafana,githubactions&theme=light">
</picture>

[Demo](#demo) · [How it works](#how-it-works) · [Quick start](#quick-start) · [Deploy](#deploying-to-google-cloud) · [Limitations](#limitations) · [Docs](docs/README.md)

</div>

A small agent on each host reports its network connections to a central
collector over gRPC. The collector turns them into Prometheus metrics, flags
unusual activity per host, and can archive the raw records to Google Cloud
Storage. A Grafana dashboard and alert rules are included.

## Demo

The included dashboard with three agents. One workstation jumps from about 500
connections per batch to over 1,100, and its deviation from baseline shoots past
the dashed threshold, so it's flagged as an anomaly.

![Grafana dashboard with three agents, showing a connection spike flagged as an anomaly](docs/images/dashboard.png)

<details>
<summary><b>The same dashboard, fed by a collector on Google Cloud</b></summary>

A Windows host streaming to the collector on GKE, with another connection spike
flagged. The red figure is records dropped by a deliberate overload test, one of the
[cloud tests](#tested-on-google-cloud) below.

![Grafana showing a Windows host reporting to the collector on GKE](docs/images/gcp-dashboard.png)

</details>

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/architecture-dark.png">
  <img alt="Agents on monitored hosts stream to one collector over gRPC. The collector exposes metrics that Prometheus scrapes and Grafana displays, detects anomalies, and can archive raw records to Cloud Storage." src="docs/images/architecture.png">
</picture>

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

**[Step-by-step guide](docs/gcp-deployment-guide.md)**, from an empty Google account to
a running collector, with costs, teardown and troubleshooting. The cluster and load
balancer cost roughly $1 to $3.50 a day while they exist.

### Tested on Google Cloud

Deployed to GKE Autopilot on 2026-12-29, with agents connecting from outside Google's
network:

| Test | Result |
|---|---|
| 50 agents, 500 records/s | Every batch acknowledged, median 201 ms (Australia to Iowa) |
| Collector pod deleted mid-stream | Agent streaming again in 9 s; all 25,521 acknowledged records were in the bucket |
| Connection spike on a real host | Flagged as an anomaly (z = 10.7) and alerted |
| Access from another network | Blocked |
| Collector's access to the bucket | Can add files; can't read, overwrite or delete them |
| 2,000 records/s, past the archive's limit | Agents unaffected, but nearly half the records weren't archived. All were counted, and an alert fired |

All 14 tests are in the [verification log](docs/verification-log.md). The deploy
workflow has since deployed to the same cluster. The teardown hasn't been run yet.

## Limitations

- **No TLS or authentication** between agents and the collector. Keep the gRPC
  port on a trusted network. The Kubernetes setup only admits an address range
  you choose.
- **One collector.** Metrics live in its memory, so it can't be scaled out as is.
- **Archiving tops out at about 830 records a second** by default. Beyond that records
  are dropped and counted. Setting `ARCHIVE_FLUSH_SECONDS=10` handled 2,000 a second.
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
scripts/                gRPC code generation, deploy settings, load test
docs/                   design notes and reference
```

[docs/](docs/README.md) covers the design decisions, protocol, metrics and a log
of what has been tested and how.

## License

[MIT](LICENSE)
