"""Bidirectional gRPC streaming client: pushes FlowBatch messages to the
collector on an interval and logs the acks streamed back."""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Iterator

import grpc

from netflow_sentry.agent.capture import FlowSource, build_source
from netflow_sentry.common.config import AgentConfig
from netflow_sentry.proto_gen import flow_pb2, flow_pb2_grpc

logger = logging.getLogger(__name__)

RECONNECT_INITIAL_SECONDS = 1.0

# Without keepalive, a collector that vanishes without closing the connection
# (host crash, network partition) would leave the stream hanging indefinitely.
CHANNEL_OPTIONS = [
    ("grpc.keepalive_time_ms", 30_000),
    ("grpc.keepalive_timeout_ms", 10_000),
]


class FlowStreamer:
    def __init__(self, config: AgentConfig, source: FlowSource | None = None):
        self._config = config
        self._source = source or build_source(config)
        self._source_lock = threading.Lock()
        self._stop_event = threading.Event()
        # Ends the current stream's batch generator; replaced on every reconnect.
        self._stream_done = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()
        self._stream_done.set()

    def _sample(self) -> None:
        try:
            with self._source_lock:
                self._source.sample()
        except Exception:
            logger.exception("failed to capture flows")

    def _drain(self) -> list[flow_pb2.FlowRecord]:
        try:
            with self._source_lock:
                return self._source.drain()
        except Exception:
            logger.exception("failed to capture flows, sending empty batch")
            return []

    def _batch_generator(self, done: threading.Event) -> Iterator[flow_pb2.FlowBatch]:
        """Yield a batch now and then every BATCH_FLUSH_SECONDS, until `done` is set."""
        while not done.is_set():
            self._sample()
            yield flow_pb2.FlowBatch(
                agent_id=self._config.agent_id,
                batch_timestamp=int(time.time()),
                records=self._drain(),
            )

            # Extra samples inside the window; the one at its end is taken above.
            flush_at = time.monotonic() + self._config.batch_flush_seconds
            while (remaining := flush_at - time.monotonic()) > 0:
                if remaining <= self._config.capture_interval_seconds:
                    done.wait(remaining)
                    break
                if done.wait(self._config.capture_interval_seconds):
                    break
                self._sample()

    def _stream_once(self) -> bool:
        """Run one stream until it ends. Returns True if any batch was acked."""
        # gRPC pulls from the generator on its own thread, which can still be
        # waiting when the stream fails. Each stream gets its own event so an old
        # generator is told to finish before a new one starts.
        done = self._stream_done = threading.Event()
        if self._stop_event.is_set():
            return False

        acked = False
        channel = grpc.insecure_channel(self._config.collector_address, options=CHANNEL_OPTIONS)
        try:
            stub = flow_pb2_grpc.FlowCollectorStub(channel)
            for ack in stub.StreamFlows(self._batch_generator(done)):
                acked = True
                logger.info(
                    "ack: success=%s records_received=%d msg=%s",
                    ack.success,
                    ack.records_received,
                    ack.message,
                )
        except grpc.RpcError as exc:
            logger.warning("stream failed: %s: %s", exc.code().name, exc.details())
        finally:
            done.set()
            channel.close()
        return acked

    def run(self) -> None:
        """Stream until stop() is called, reconnecting with exponential backoff."""
        logger.info(
            "agent %s streaming to collector at %s (%s mode)",
            self._config.agent_id,
            self._config.collector_address,
            self._config.capture_mode,
        )
        self._source.start()
        backoff = RECONNECT_INITIAL_SECONDS
        try:
            while not self._stop_event.is_set():
                if self._stream_once():
                    backoff = RECONNECT_INITIAL_SECONDS
                if self._stop_event.is_set():
                    break
                # Jitter keeps a fleet of agents from reconnecting in lockstep
                # after a collector restart.
                delay = min(backoff, self._config.reconnect_max_seconds) * random.uniform(0.5, 1)
                logger.info("reconnecting in %.1fs", delay)
                self._stop_event.wait(delay)
                backoff = min(backoff * 2, self._config.reconnect_max_seconds)
        finally:
            self._source.close()
