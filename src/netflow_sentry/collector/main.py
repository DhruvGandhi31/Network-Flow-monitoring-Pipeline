"""Collector entrypoint: starts the gRPC server and the Prometheus /metrics
HTTP server side by side."""

from __future__ import annotations

import logging
import signal

from prometheus_client import start_http_server

from netflow_sentry.collector.anomaly import build_detector
from netflow_sentry.collector.archive import build_archiver
from netflow_sentry.collector.server import FlowCollectorServicer, build_server
from netflow_sentry.common.config import CollectorConfig

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

# Agent streams are long-lived, so stop() always waits out the full grace period.
# Keep it short so shutdown + the archiver's final flush finish well inside the
# container runtime's stop timeout (observed as low as ~3s on Docker Desktop).
SHUTDOWN_GRACE_SECONDS = 1


def serve() -> None:
    config = CollectorConfig.from_env()

    start_http_server(config.metrics_port)
    logger.info("Prometheus metrics exposed on :%d/metrics", config.metrics_port)

    detector = build_detector(
        config.anomaly_threshold, config.anomaly_alpha, config.anomaly_warmup_batches
    )
    archiver = build_archiver(config)

    server = build_server(FlowCollectorServicer(archiver, detector), config.max_agent_streams)
    server.add_insecure_port(f"[::]:{config.grpc_port}")
    server.start()
    logger.info("gRPC FlowCollector listening on :%d", config.grpc_port)

    # Kubernetes (and `docker stop`) send SIGTERM; stop gracefully so the
    # archiver's final flush below runs instead of losing the buffered records.
    signal.signal(signal.SIGTERM, lambda *_: server.stop(grace=SHUTDOWN_GRACE_SECONDS))

    try:
        server.wait_for_termination()
    except KeyboardInterrupt:
        server.stop(grace=SHUTDOWN_GRACE_SECONDS).wait()
    finally:
        if archiver is not None:
            archiver.close()


if __name__ == "__main__":
    serve()
