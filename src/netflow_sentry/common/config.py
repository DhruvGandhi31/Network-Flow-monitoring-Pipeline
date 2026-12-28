"""Shared configuration, sourced from environment variables so both the
agent and collector run unmodified in Docker/GCP without code changes."""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass

CAPTURE_MODES = ("snapshot", "pcap")


def _positive_float(name: str, default: str) -> float:
    value = float(os.environ.get(name, default))
    if value <= 0:
        raise ValueError(f"{name} must be greater than 0, got {value}")
    return value


@dataclass(frozen=True)
class AgentConfig:
    agent_id: str
    collector_address: str
    capture_interval_seconds: float = 5.0
    batch_flush_seconds: float = 5.0
    capture_mode: str = "snapshot"
    pcap_interface: str = ""
    pcap_filter: str = ""
    reconnect_max_seconds: float = 30.0

    @classmethod
    def from_env(cls) -> AgentConfig:
        capture_mode = os.environ.get("CAPTURE_MODE", "snapshot")
        if capture_mode not in CAPTURE_MODES:
            raise ValueError(f"CAPTURE_MODE must be one of {CAPTURE_MODES}, got {capture_mode!r}")
        return cls(
            agent_id=os.environ.get("AGENT_ID") or socket.gethostname(),
            collector_address=os.environ.get("COLLECTOR_ADDRESS", "localhost:50051"),
            capture_interval_seconds=_positive_float("CAPTURE_INTERVAL_SECONDS", "5"),
            batch_flush_seconds=_positive_float("BATCH_FLUSH_SECONDS", "5"),
            capture_mode=capture_mode,
            pcap_interface=os.environ.get("PCAP_INTERFACE", ""),
            pcap_filter=os.environ.get("PCAP_FILTER", ""),
            reconnect_max_seconds=_positive_float("RECONNECT_MAX_SECONDS", "30"),
        )


@dataclass(frozen=True)
class CollectorConfig:
    grpc_port: int = 50051
    metrics_port: int = 9100
    max_agent_streams: int = 64
    archive_bucket: str = ""
    archive_local_dir: str = ""
    archive_flush_seconds: float = 60.0
    archive_max_buffered_records: int = 50_000
    anomaly_threshold: float = 4.0
    anomaly_alpha: float = 0.1
    anomaly_warmup_batches: int = 12

    @classmethod
    def from_env(cls) -> CollectorConfig:
        return cls(
            grpc_port=int(os.environ.get("GRPC_PORT", "50051")),
            metrics_port=int(os.environ.get("METRICS_PORT", "9100")),
            max_agent_streams=int(os.environ.get("MAX_AGENT_STREAMS", "64")),
            archive_bucket=os.environ.get("ARCHIVE_BUCKET", ""),
            archive_local_dir=os.environ.get("ARCHIVE_LOCAL_DIR", ""),
            archive_flush_seconds=_positive_float("ARCHIVE_FLUSH_SECONDS", "60"),
            archive_max_buffered_records=int(
                os.environ.get("ARCHIVE_MAX_BUFFERED_RECORDS", "50000")
            ),
            anomaly_threshold=float(os.environ.get("ANOMALY_THRESHOLD", "4")),
            anomaly_alpha=float(os.environ.get("ANOMALY_ALPHA", "0.1")),
            anomaly_warmup_batches=int(os.environ.get("ANOMALY_WARMUP_BATCHES", "12")),
        )
