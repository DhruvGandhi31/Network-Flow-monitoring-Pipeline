# Components

## `common/config.py`

Two frozen dataclasses, each with a `from_env()` classmethod — the only place
environment variables are read in the whole codebase.

`AgentConfig` and `CollectorConfig`. Every variable is described in
`configuration.md`. Values that can't work (a zero interval, an unknown
`CAPTURE_MODE`) raise at startup.

## Agent — `src/netflow_sentry/agent/`

### `capture.py`

`capture_flows(agent_id: str) -> list[FlowRecord]`

1. Calls `psutil.net_connections(kind="inet")`.
2. Skips any connection with no `laddr` (nothing to report).
3. For each remaining connection: unpacks `laddr`/`raddr` tuples (defaulting
   `raddr` to `("", 0)` when there's no peer — e.g. a `LISTEN` socket),
   derives `protocol` from `conn.type` (psutil's `SOCK_STREAM`=1 → `"tcp"`,
   else `"udp"`), resolves the process name via `_process_name(pid)` (which
   swallows `psutil.NoSuchProcess`/`AccessDenied` and returns `""`), and
   builds a `flow_pb2.FlowRecord`.

No filtering by protocol/state — every visible connection becomes a record.

A capture mode is a `FlowSource`: `start()`, `sample()`, `drain()`, `close()`.
`build_source(config)` picks one from `CAPTURE_MODE`.

`SnapshotSource` is the default. `sample()` takes a snapshot, and `drain()`
returns the connections seen since the last drain, each once and in its latest
state. A connection still open in the next batch is reported again: this is a
snapshot model, not an event model.

### `pcap_capture.py`

`PcapSource` counts bytes and packets with scapy.

- `open_capture()` opens the interface through libpcap/Npcap, before the sniffer
  thread starts, so missing privileges stop the agent with a clear error. It
  forces libpcap because scapy's own Linux socket has a 64 KB buffer: a 1 MB
  transfer in testing was counted as 154 KB.
- `FlowTable` adds each packet to its flow, oriented as local → remote using the
  host's own addresses. It holds at most 50,000 flows per batch window.
- `drain()` joins the flows with the connection table to fill in process, pid and
  status. A connection that has already closed may have no process name.
- Sizes are IP-layer bytes, so they include IP and TCP/UDP headers but not
  Ethernet framing.
- Packets the kernel dropped because the agent fell behind are logged.

### `collector_client.py` — `FlowStreamer`

- `_batch_generator()` yields a batch immediately and then every
  `BATCH_FLUSH_SECONDS`, sampling every `CAPTURE_INTERVAL_SECONDS` in between.
  If capture fails, the error is logged and an **empty** batch is sent.
- `_stream_once()` runs one gRPC stream (no TLS, no auth) and logs the acks.
- `run()` repeats that until `stop()`, with exponential backoff and jitter
  between attempts.
- `stop()` interrupts any wait, so the agent exits promptly and the stream is
  closed cleanly.

### `main.py`

Configures logging, builds the streamer, and calls `stop()` on `SIGINT` or
`SIGTERM`.

## Collector — `src/netflow_sentry/collector/`

### `metrics.py`

Module-level Prometheus objects (created once at import time — this is why
`prometheus_client`'s default global registry naturally has a single
instance of each metric per process):

| Metric | Type | Labels | Meaning |
|---|---|---|---|
| `netflow_flows_received_total` | Counter | `agent_id`, `protocol`, `status` | Incremented once per `FlowRecord` in every batch |
| `netflow_batches_received_total` | Counter | `agent_id` | Incremented once per `FlowBatch` |
| `netflow_active_agents` | Gauge | *(none)* | Distinct agents with an open stream right now |
| `netflow_last_batch_size` | Gauge | `agent_id` | `len(records)` from the most recent batch for that agent |
| `netflow_bytes_total` | Counter | `agent_id`, `protocol`, `direction` | IP-layer bytes, `sent` or `received`. pcap mode only |
| `netflow_packets_total` | Counter | `agent_id`, `protocol`, `direction` | Packets. pcap mode only |
| `netflow_flow_baseline` | Gauge | `agent_id` | Records per batch the anomaly detector expects |
| `netflow_flow_zscore` | Gauge | `agent_id` | How far the latest batch was from that, in standard deviations |
| `netflow_anomalies_total` | Counter | `agent_id`, `kind` | Batches beyond `ANOMALY_THRESHOLD`; `kind` is `spike` or `drop` |
| `netflow_archive_*_total` | Counter | *(none)* | See `archive.py` below |

`record_batch()` and `record_score()` update these per batch; see
`architecture.md` for why they're separate from the gRPC servicer.
`agent_connected()` and `agent_disconnected()` follow streams opening and
closing. When an agent's last stream closes its gauges are removed, so the
dashboard doesn't keep showing its final values.

### `anomaly.py`

`AnomalyDetector.observe(agent_id, value)` returns a `Score` (baseline, z-score,
kind). See "Why anomaly detection runs in the collector" in `architecture.md`.

### `server.py` — `FlowCollectorServicer`

Implements the generated `flow_pb2_grpc.FlowCollectorServicer` base class.
`StreamFlows(self, request_iterator, context)` is a generator method:
for each batch it updates metrics, hands the
records to the archiver, scores the batch, and yields a `BatchAck`. The first
batch's `agent_id` identifies the whole stream.

Logs stream open/close (with `context.peer()`, the client address) and a
running batch count in a `finally` block, so a disconnect is always visible
in collector logs even if the loop exits via exception.

### `main.py`

Starts the Prometheus HTTP exporter (`prometheus_client.start_http_server`)
on `METRICS_PORT` **before** starting the gRPC server, so `/metrics` is
guaranteed reachable as soon as the process is listening on `GRPC_PORT`.
`build_server()` in `server.py` creates the gRPC server. Each open stream holds
one worker thread, so `MAX_AGENT_STREAMS` (default 64) is the agent limit;
streams beyond it are refused with `RESOURCE_EXHAUSTED`.

It also builds the optional archiver (`build_archiver`) and handles shutdown:
`SIGTERM` (sent by Kubernetes and `docker stop`) and Ctrl+C both call
`server.stop(grace=1)`, after which `archiver.close()` does a final flush so
buffered records aren't lost on a normal stop. The grace period is
deliberately short: agent streams are long-lived, so `stop()` always waits it
out, and it must fit inside the runtime's stop timeout (Docker Desktop was
observed killing the container after ~3s, which an earlier `grace=5` exceeded).

### `archive.py`

Durable archival of raw `FlowRecord`s, enabled by `ARCHIVE_BUCKET` (GCS) or
`ARCHIVE_LOCAL_DIR` (dev). Pieces:

- `FlowArchiver` — `add(records)` is called from gRPC handler threads and only
  appends to an in-memory buffer, so slow or failing storage can never stall
  an agent stream. A daemon thread calls `flush()` every
  `ARCHIVE_FLUSH_SECONDS`, writing everything buffered as **one**
  gzipped NDJSON object (one line per record, plus a collector-side
  `received_at`). One object per batch would create an object every few
  seconds per agent.
- Failure handling: a failed write increments
  `netflow_archive_write_failures_total` and the rows are put back at the
  front of the buffer to be retried on the next flush. The buffer is capped
  at `ARCHIVE_MAX_BUFFERED_RECORDS`; overflow drops the newest records on
  `add()` (or the oldest on re-buffering) and counts them in
  `netflow_archive_records_dropped_total`. Loss is bounded and visible rather
  than unbounded memory growth.
- `Sink` — a one-method protocol (`write(name, bytes)`). `GCSSink` uploads to
  a bucket via Application Default Credentials (the `google-cloud-storage`
  import is lazy, so it stays an optional `.[gcp]` dependency; the collector
  Dockerfile installs it). `LocalDirSink` writes under a directory.
- Object names are Hive-style partitioned:
  `flows/dt=YYYY-MM-DD/hour=HH/<timestamp>-<rand>.ndjson.gz` (UTC), so
  BigQuery/Athena-style tools can prune by date later.
- `record_to_dict` serializes fields explicitly rather than using
  `MessageToDict`, which would turn `int64` fields into strings. A test
  asserts it covers every field in `flow.proto`.
