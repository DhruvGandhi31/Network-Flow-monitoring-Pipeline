"""Flow capture: snapshots active network connections via psutil.

This is the default capture mode. It reads the OS connection table (like
`netstat`), so it is portable and needs no packet-capture privileges, but it
has no byte or packet counts. See pcap_capture.py for the mode that does.
"""

from __future__ import annotations

import socket
import time
from typing import Protocol

import psutil

from netflow_sentry.common.config import AgentConfig
from netflow_sentry.proto_gen import flow_pb2


class FlowSource(Protocol):
    """What FlowStreamer needs from a capture mode."""

    def start(self) -> None: ...

    def sample(self) -> None:
        """Observe the network now. Called every CAPTURE_INTERVAL_SECONDS."""

    def drain(self) -> list[flow_pb2.FlowRecord]:
        """Return everything observed since the last drain, and reset."""

    def close(self) -> None: ...


def _process_name(pid: int | None) -> str:
    if not pid:
        return ""
    try:
        return psutil.Process(pid).name()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return ""


def capture_flows(agent_id: str) -> list[flow_pb2.FlowRecord]:
    """Snapshot current inet connections and convert them to FlowRecords."""
    now = int(time.time())
    records: list[flow_pb2.FlowRecord] = []
    # A process often owns many connections; look each name up once per snapshot.
    names: dict[int | None, str] = {}

    for conn in psutil.net_connections(kind="inet"):
        if not conn.laddr:
            continue

        laddr_ip, laddr_port = conn.laddr
        raddr_ip, raddr_port = conn.raddr if conn.raddr else ("", 0)
        protocol = "tcp" if conn.type == socket.SOCK_STREAM else "udp"
        if conn.pid not in names:
            names[conn.pid] = _process_name(conn.pid)

        records.append(
            flow_pb2.FlowRecord(
                src_ip=laddr_ip,
                src_port=laddr_port,
                dst_ip=raddr_ip,
                dst_port=raddr_port,
                protocol=protocol,
                status=conn.status or "NONE",
                process_name=names[conn.pid],
                pid=conn.pid or 0,
                timestamp_unix=now,
                agent_id=agent_id,
            )
        )

    return records


class SnapshotSource:
    """Merges the snapshots taken within one batch window.

    With the default settings there is one snapshot per batch. Setting
    CAPTURE_INTERVAL_SECONDS below BATCH_FLUSH_SECONDS samples more often, which
    catches connections that open and close between two batches. A connection
    seen in several snapshots is reported once, in its most recent state.
    """

    def __init__(self, agent_id: str):
        self._agent_id = agent_id
        self._seen: dict[tuple, flow_pb2.FlowRecord] = {}

    def start(self) -> None:
        pass

    def sample(self) -> None:
        for r in capture_flows(self._agent_id):
            self._seen[(r.protocol, r.src_ip, r.src_port, r.dst_ip, r.dst_port, r.pid)] = r

    def drain(self) -> list[flow_pb2.FlowRecord]:
        seen, self._seen = self._seen, {}
        return list(seen.values())

    def close(self) -> None:
        pass


def build_source(config: AgentConfig) -> FlowSource:
    """Return the flow source for the configured CAPTURE_MODE."""
    if config.capture_mode == "pcap":
        # Imported lazily: scapy is an optional dependency (`.[pcap]`).
        from netflow_sentry.agent.pcap_capture import PcapSource

        return PcapSource(
            config.agent_id, interface=config.pcap_interface, bpf_filter=config.pcap_filter
        )
    return SnapshotSource(config.agent_id)
