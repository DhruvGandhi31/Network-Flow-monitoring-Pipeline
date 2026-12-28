"""gRPC servicer implementing the FlowCollector service.

Agents open one long-lived bidirectional stream and push FlowBatch messages;
for each batch received, we update Prometheus metrics and send back an ack.
"""

from __future__ import annotations

import logging
from concurrent import futures

import grpc

from netflow_sentry.collector import metrics
from netflow_sentry.collector.anomaly import AnomalyDetector
from netflow_sentry.collector.archive import FlowArchiver
from netflow_sentry.proto_gen import flow_pb2, flow_pb2_grpc

logger = logging.getLogger(__name__)

SERVER_OPTIONS = [
    # Notice agents that vanished without closing their stream.
    ("grpc.keepalive_time_ms", 30_000),
    ("grpc.keepalive_timeout_ms", 10_000),
    # Accept the agents' own 30s keepalive pings. The default (5 min) would drop
    # agents that send batches less often than that for "too many pings".
    ("grpc.http2.min_recv_ping_interval_without_data_ms", 10_000),
    # Without this, a second collector on the same port silently shares its traffic.
    ("grpc.so_reuseport", 0),
]


class FlowCollectorServicer(flow_pb2_grpc.FlowCollectorServicer):
    def __init__(
        self, archiver: FlowArchiver | None = None, detector: AnomalyDetector | None = None
    ):
        self._archiver = archiver
        self._detector = detector

    def StreamFlows(self, request_iterator, context):
        peer = context.peer()
        logger.info("agent stream opened: %s", peer)
        batch_count = 0
        # One stream belongs to one agent, identified by its first batch.
        agent_id: str | None = None
        try:
            for batch in request_iterator:
                batch_count += 1
                if agent_id is None:
                    agent_id = batch.agent_id
                    metrics.agent_connected(agent_id)
                self._process(agent_id, batch.records)
                logger.debug(
                    "batch #%d from %s: %d records", batch_count, agent_id, len(batch.records)
                )
                yield flow_pb2.BatchAck(
                    success=True,
                    records_received=len(batch.records),
                    message=f"ok:batch#{batch_count}",
                )
        finally:
            if agent_id is not None:
                metrics.agent_disconnected(agent_id)
            logger.info("agent stream closed: %s (%d batches)", peer, batch_count)

    def _process(self, agent_id: str, records) -> None:
        metrics.record_batch(agent_id, records)
        if self._archiver is not None:
            self._archiver.add(records)
        if self._detector is not None:
            score = self._detector.observe(agent_id, len(records))
            metrics.record_score(agent_id, score)
            if score.kind:
                logger.warning(
                    "anomaly: %s from %s: %d records, expected about %.0f (z=%.1f)",
                    score.kind,
                    agent_id,
                    len(records),
                    score.baseline,
                    score.zscore,
                )


def build_server(servicer: FlowCollectorServicer, max_agent_streams: int) -> grpc.Server:
    """Create a gRPC server for the servicer. The caller binds a port and starts it."""
    # Each open stream occupies a worker thread for its whole life. Refuse streams
    # beyond that (agents log RESOURCE_EXHAUSTED and retry) instead of leaving them
    # queued forever with no error on either side.
    server = grpc.server(
        futures.ThreadPoolExecutor(max_workers=max_agent_streams),
        maximum_concurrent_rpcs=max_agent_streams,
        options=SERVER_OPTIONS,
    )
    flow_pb2_grpc.add_FlowCollectorServicer_to_server(servicer, server)
    return server
