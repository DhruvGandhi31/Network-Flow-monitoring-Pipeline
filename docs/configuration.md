# Configuration reference

All configuration is environment variables, read exclusively in
`src/netflow_sentry/common/config.py`. There are no config files, no CLI
flags, and no hardcoded addresses in application code.

| Variable | Read by | Default | Purpose |
|---|---|---|---|
| `AGENT_ID` | `AgentConfig` | `socket.gethostname()` | Label attached to every `FlowRecord`/`FlowBatch` from this agent, and to every Prometheus metric series it produces. Set explicitly (e.g. `agent-local-1` in Compose) when the hostname isn't meaningful, or to distinguish multiple agents on one host. |
| `COLLECTOR_ADDRESS` | `AgentConfig` | `localhost:50051` | `host:port` the agent's gRPC channel connects to. `collector:50051` inside Compose (Docker DNS), `localhost:50051` for a bare local process. |
| `CAPTURE_INTERVAL_SECONDS` | `AgentConfig` | `5` | How often the connection table is sampled. Below `BATCH_FLUSH_SECONDS`, several samples are merged into each batch, which catches connections that open and close between batches. At or above it, there is one sample per batch. No effect in pcap mode. |
| `BATCH_FLUSH_SECONDS` | `AgentConfig` | `5` | How often a `FlowBatch` is sent. |
| `CAPTURE_MODE` | `AgentConfig` | `snapshot` | `snapshot` (connection table) or `pcap` (byte and packet counts; needs the `pcap` extra and capture privileges). |
| `PCAP_INTERFACE` | `AgentConfig` | *(scapy's default)* | Interface to capture on, in pcap mode. |
| `PCAP_FILTER` | `AgentConfig` | *(none)* | BPF filter for pcap mode, e.g. `not port 50051` to leave out the agent's own traffic. |
| `RECONNECT_MAX_SECONDS` | `AgentConfig` | `30` | Upper limit on the delay between reconnection attempts. |
| `GRPC_PORT` | `CollectorConfig` | `50051` | Port the collector's gRPC server binds (`[::]:{port}`, all interfaces). |
| `METRICS_PORT` | `CollectorConfig` | `9100` | Port serving the Prometheus `/metrics` endpoint. |
| `MAX_AGENT_STREAMS` | `CollectorConfig` | `64` | How many agents can be connected at once. Each uses one thread. |
| `ANOMALY_THRESHOLD` | `CollectorConfig` | `4` | Standard deviations from an agent's baseline at which a batch is an anomaly. `0` disables detection. |
| `ANOMALY_ALPHA` | `CollectorConfig` | `0.1` | Weight of each new batch in the baseline, between 0 and 1. Higher adapts faster and forgets sooner. |
| `ANOMALY_WARMUP_BATCHES` | `CollectorConfig` | `12` | Batches to learn from before flagging anything (one minute at the default interval). |
| `ARCHIVE_BUCKET` | `CollectorConfig` | *(unset)* | GCS bucket for raw-record archival. Unset (and no `ARCHIVE_LOCAL_DIR`) disables archival entirely. Credentials come from Application Default Credentials (Workload Identity on GKE). |
| `ARCHIVE_LOCAL_DIR` | `CollectorConfig` | *(unset)* | Archive to this local directory instead of GCS — for development/testing without cloud access. Setting both this and `ARCHIVE_BUCKET` is a startup error. |
| `ARCHIVE_FLUSH_SECONDS` | `CollectorConfig` | `60` | Interval at which buffered records are written as a single object. Together with the cap below this limits archival to about 830 records a second; lower it if records are being dropped. |
| `ARCHIVE_MAX_BUFFERED_RECORDS` | `CollectorConfig` | `50000` | Cap on records held in memory awaiting a flush; overflow is dropped and counted in `netflow_archive_records_dropped_total`. |

## Where each is set today

- **Bare local process**: not set at all (defaults apply), or exported
  manually — e.g. `$env:COLLECTOR_ADDRESS = "localhost:50051"` in PowerShell.
- **Docker Compose**: `deploy/docker-compose.yml`, under each service's
  `environment:` block.
- **CI**: not set — the CI pipeline only lints/tests/builds, it doesn't run
  the services against each other.
- **Kubernetes**: the `env:` block in `deploy/k8s/deployment.yaml`. The bucket
  comes from `deploy/k8s/settings.yaml`.
