# Architecture

## Data flow

```
┌──────────┐   bidirectional gRPC stream    ┌────────────┐   scrape /metrics   ┌────────────┐   PromQL   ┌─────────┐
│  Agent   │ ───── FlowBatch (every N s) ──▶│  Collector │◀────────────────────│ Prometheus │◀───────────│ Grafana │
│ (psutil) │◀──── BatchAck (per batch) ──── │ gRPC:50051 │      every 5s       │   :9090    │            │  :3000  │
└──────────┘                                │ HTTP:9100  │                     └────────────┘            └─────────┘
   × N hosts                                └────────────┘
   (one agent per
   monitored host)
```

Two independent transport hops:

1. **Agent → Collector**: gRPC, push-based, real-time, one persistent
   connection per agent.
2. **Prometheus → Collector**: HTTP pull, on a fixed interval, stateless —
   Prometheus doesn't know or care how many agents are connected; it only
   reads whatever counters/gauges are currently in the collector's process
   memory.

The collector is the only component that talks to both sides. Its metric state
and anomaly baselines live in process memory, so a restart resets counters to
zero (Prometheus' `rate()` and `increase()` handle that) and each agent's
baseline is learned again. Raw records outlive the process only when archival
is enabled (`collector/archive.py`).

## What happens when a connection fails

- **Collector restarts or is unreachable:** the agent logs the error and
  reconnects with exponential backoff (1s doubling to `RECONNECT_MAX_SECONDS`,
  with random jitter so a fleet doesn't return in lockstep). The backoff resets
  once a batch is acknowledged.
- **Peer vanishes without closing the connection** (host crash, network
  partition): both sides send gRPC keepalive pings every 30s and give up after
  10s without a reply.
- **Too many agents:** a stream occupies one collector thread, so streams beyond
  `MAX_AGENT_STREAMS` are refused with `RESOURCE_EXHAUSTED` and the agent
  retries.
- **What can be lost:** batches are not replayed. One in flight when a stream
  breaks is gone. In snapshot mode the next snapshot covers the same
  connections; in pcap mode that interval's byte counts are missed.

## Why bidirectional gRPC streaming (not unary calls, not REST)

A unary `SendBatch(FlowBatch) returns (BatchAck)` RPC would work, but it pays
a new-stream/connection-setup style cost model per batch and doesn't
naturally express "this agent is continuously reporting." Bidirectional
streaming (`rpc StreamFlows(stream FlowBatch) returns (stream BatchAck)`)
matches the actual shape of the problem: one agent opens one connection for
its entire lifetime and pushes an indefinite sequence of batches down it,
while acks flow back on the same connection without a new handshake each
time.

Concretely, in `agent/collector_client.py`, `FlowStreamer._batch_generator()`
is a Python generator that yields `FlowBatch` messages on a timer; that
generator is passed directly as the *request* to `stub.StreamFlows(...)`,
and iterating the *return value* of that call consumes the server's ack
stream. Both directions are live on the same call, on the same TCP
connection, which is the point.

## Why a connection-table snapshot instead of packet capture

`agent/capture.py` calls `psutil.net_connections(kind="inet")`, which reads
the OS's connection table (like `netstat`) — not raw packets. This was a
deliberate scope decision:

- **Portable**: works unmodified on Windows, Linux, and macOS, and inside an
  unprivileged Docker container.
- **No elevated privileges required** in the common case (some connections
  owned by other users/processes may be invisible without admin/root, but
  the agent doesn't crash or need `CAP_NET_RAW`/npcap either way).
- **Honest about the trade-off**: it captures connection *metadata*
  (endpoints, protocol, state, owning process) on each snapshot, not
  byte/packet *volume*. A true NetFlow/sFlow-style collector reports byte
  counters per flow; this doesn't, and the README/roadmap says so explicitly
  rather than implying otherwise.

`CAPTURE_MODE=pcap` (`agent/pcap_capture.py`) is the opt-in alternative that
does count bytes and packets. It is not the default because it needs elevated
privileges. Packets are only counted, never stored or sent anywhere, and the
capture is not promiscuous, so it sees only the host's own traffic. Two limits
to know about: it listens on one interface, and it decodes packets in Python,
so on a busy link the kernel will drop some. The agent logs how many, and
`PCAP_FILTER` narrows what it has to look at.

## Why anomaly detection runs in the collector

`collector/anomaly.py` scores each batch as it arrives. The alternative was
PromQL (`stddev_over_time` and friends), but that only sees the value at each
scrape, so a one-second spike between scrapes would be missed.

Each agent gets an exponentially weighted mean and variance of records per
batch. Three details keep it usable:

- **A floor on the standard deviation** (5% of the mean, at least 1 record).
  A container agent that always reports 3 connections has zero variance, and
  without a floor a 4th would be an extreme outlier.
- **Outliers are clamped before they update the baseline**, so one spike can't
  hide the next.
- **They still count a little**, so a lasting change in level alerts, then
  becomes the new normal within a few batches.

It knows nothing about time of day or about individual destinations: a slow
increase, or a change that keeps the connection count the same, is not flagged.

## Why metrics.py is separate from server.py

`collector/metrics.py` defines the Prometheus metric objects and one pure
function, `record_batch(agent_id, records)`, that updates them. `server.py`
contains only gRPC plumbing (`FlowCollectorServicer.StreamFlows`) and calls
`record_batch()` per received batch. This split means the metric-update
logic — the part actually worth unit testing — can be tested by calling
`record_batch()` directly with synthetic protobuf messages (see
`tests/test_metrics.py`), without standing up a gRPC server or a network
socket.

## Why all configuration is environment variables

`common/config.py` defines `AgentConfig.from_env()` and
`CollectorConfig.from_env()`. No file paths, no CLI flags, no hardcoded
addresses anywhere in `agent/` or `collector/`. This is what makes the exact
same Docker image behave correctly in three different contexts without a
rebuild: a bare local process (`COLLECTOR_ADDRESS=localhost:50051`), a
Compose service (`COLLECTOR_ADDRESS=collector:50051`, resolved by Docker's
embedded DNS), and a Kubernetes pod (`deploy/k8s/deployment.yaml`). This is the
standard 12-factor-app pattern.
