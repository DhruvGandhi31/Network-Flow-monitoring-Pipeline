"""Prometheus metric definitions and update logic for the collector.

Kept separate from the gRPC service so it can be unit tested without
spinning up a server.
"""

from __future__ import annotations

import contextlib
import threading
from collections import Counter as Tally

from prometheus_client import Counter, Gauge

from netflow_sentry.collector.anomaly import Score

FLOWS_RECEIVED_TOTAL = Counter(
    "netflow_flows_received_total",
    "Total number of flow records received, by protocol and status.",
    ["agent_id", "protocol", "status"],
)

BATCHES_RECEIVED_TOTAL = Counter(
    "netflow_batches_received_total",
    "Total number of flow batches received from agents.",
    ["agent_id"],
)

ACTIVE_AGENTS = Gauge(
    "netflow_active_agents",
    "Number of distinct agents with an open stream to this collector.",
)

LAST_BATCH_SIZE = Gauge(
    "netflow_last_batch_size",
    "Number of records in the most recently received batch, by agent.",
    ["agent_id"],
)

BYTES_TOTAL = Counter(
    "netflow_bytes_total",
    "Traffic volume seen by agents in pcap mode, at the IP layer.",
    ["agent_id", "protocol", "direction"],
)

PACKETS_TOTAL = Counter(
    "netflow_packets_total",
    "Packets seen by agents in pcap mode.",
    ["agent_id", "protocol", "direction"],
)

FLOW_BASELINE = Gauge(
    "netflow_flow_baseline",
    "Expected records per batch (exponentially weighted mean), by agent.",
    ["agent_id"],
)

FLOW_ZSCORE = Gauge(
    "netflow_flow_zscore",
    "Deviation of the latest batch from the baseline, in standard deviations, by agent.",
    ["agent_id"],
)

ANOMALIES_TOTAL = Counter(
    "netflow_anomalies_total",
    "Batches whose record count deviated from the baseline by more than the threshold.",
    ["agent_id", "kind"],
)

ARCHIVE_OBJECTS_WRITTEN_TOTAL = Counter(
    "netflow_archive_objects_written_total",
    "Total number of archive objects successfully written to storage.",
)

ARCHIVE_RECORDS_WRITTEN_TOTAL = Counter(
    "netflow_archive_records_written_total",
    "Total number of flow records successfully archived.",
)

ARCHIVE_WRITE_FAILURES_TOTAL = Counter(
    "netflow_archive_write_failures_total",
    "Total number of failed archive writes (records are re-buffered and retried).",
)

ARCHIVE_RECORDS_DROPPED_TOTAL = Counter(
    "netflow_archive_records_dropped_total",
    "Total number of records dropped because the archive buffer was full.",
)

_open_streams: Tally[str] = Tally()
_streams_lock = threading.Lock()


def agent_connected(agent_id: str) -> None:
    """Note that an agent opened a stream."""
    with _streams_lock:
        _open_streams[agent_id] += 1
        ACTIVE_AGENTS.set(len(_open_streams))
    # Export the anomaly counters at 0 straight away. Prometheus' increase() can't
    # see the first event of a series that only appears when it happens.
    for kind in ("spike", "drop"):
        ANOMALIES_TOTAL.labels(agent_id=agent_id, kind=kind)


def agent_disconnected(agent_id: str) -> None:
    """Note that an agent's stream closed.

    An agent that reconnects can briefly have two streams, so it only counts as gone
    when the last one closes. Its gauges are then removed: they describe the present,
    and would otherwise keep reporting the final batch forever.
    """
    with _streams_lock:
        _open_streams[agent_id] -= 1
        if _open_streams[agent_id] > 0:
            return
        del _open_streams[agent_id]
        ACTIVE_AGENTS.set(len(_open_streams))
        for gauge in (LAST_BATCH_SIZE, FLOW_BASELINE, FLOW_ZSCORE):
            with contextlib.suppress(KeyError):  # never set, e.g. detection disabled
                gauge.remove(agent_id)


def record_batch(agent_id: str, records) -> None:
    """Update Prometheus metrics for a single received FlowBatch."""
    BATCHES_RECEIVED_TOTAL.labels(agent_id=agent_id).inc()
    LAST_BATCH_SIZE.labels(agent_id=agent_id).set(len(records))

    # Tally first: a batch has hundreds of records but only a few label sets.
    flows: Tally[tuple[str, str]] = Tally()
    volume: Tally[tuple[str, str]] = Tally()
    packets: Tally[tuple[str, str]] = Tally()
    for record in records:
        protocol = record.protocol or "unknown"
        flows[(protocol, record.status or "unknown")] += 1
        volume[(protocol, "sent")] += record.bytes_sent
        volume[(protocol, "received")] += record.bytes_received
        packets[(protocol, "sent")] += record.packets_sent
        packets[(protocol, "received")] += record.packets_received

    for (protocol, status), n in flows.items():
        FLOWS_RECEIVED_TOTAL.labels(agent_id=agent_id, protocol=protocol, status=status).inc(n)
    for metric, tally in ((BYTES_TOTAL, volume), (PACKETS_TOTAL, packets)):
        for (protocol, direction), n in tally.items():
            if n:  # always 0 in snapshot mode; don't export empty series
                metric.labels(agent_id=agent_id, protocol=protocol, direction=direction).inc(n)


def record_score(agent_id: str, score: Score) -> None:
    """Update the anomaly metrics for a single scored batch."""
    FLOW_BASELINE.labels(agent_id=agent_id).set(score.baseline)
    FLOW_ZSCORE.labels(agent_id=agent_id).set(score.zscore)
    if score.kind:
        ANOMALIES_TOTAL.labels(agent_id=agent_id, kind=score.kind).inc()
