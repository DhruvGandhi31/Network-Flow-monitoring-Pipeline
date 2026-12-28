"""Packet-capture mode: real byte and packet counts per flow, via scapy.

Opt in with CAPTURE_MODE=pcap. Needs `pip install .[pcap]` plus permission to
open a raw capture: root or CAP_NET_RAW on Linux, Npcap on Windows.

Packets are only counted, never stored or forwarded. The agent keeps one small
counter object per flow and discards the packet.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

import psutil

from netflow_sentry.agent.capture import capture_flows
from netflow_sentry.proto_gen import flow_pb2

logger = logging.getLogger(__name__)

# (protocol, local_ip, local_port, remote_ip, remote_port)
FlowKey = tuple[str, str, int, str, int]


@dataclass
class FlowCounters:
    bytes_sent: int = 0
    bytes_received: int = 0
    packets_sent: int = 0
    packets_received: int = 0


def open_capture(interface: str = "", bpf_filter: str = ""):
    """Open a live capture through libpcap (Npcap on Windows) and return its socket."""
    # Importing the layer modules is what teaches scapy to decode Ethernet and IP.
    # Without them every captured packet is an opaque blob.
    import scapy.layers.inet
    import scapy.layers.inet6
    import scapy.layers.l2  # noqa: F401
    from scapy.config import conf

    # On Linux scapy defaults to a raw socket with a 64 KB buffer. Offloaded packets
    # are up to 64 KB each, so that loses most of a bulk transfer. libpcap uses a
    # 2 MB ring and reports what it drops.
    conf.use_pcap = True
    if not conf.use_pcap:  # scapy resets it when the library is missing
        raise OSError("libpcap is not installed")
    # Not promiscuous: only this host's own traffic is wanted.
    return conf.L2listen(iface=interface or None, filter=bpf_filter or None, promisc=False)


def dropped_by_kernel(capture) -> int:
    """Packets the kernel discarded since the capture opened because we fell behind."""
    from ctypes import byref

    from scapy.libs.winpcapy import pcap_stat, pcap_stats

    stats = pcap_stat()
    if pcap_stats(capture.pcap_fd.pcap, byref(stats)) != 0:
        return 0
    return stats.ps_drop


def local_addresses() -> set[str]:
    """IP addresses assigned to this host, without IPv6 zone suffixes."""
    return {
        addr.address.split("%")[0]
        for addrs in psutil.net_if_addrs().values()
        for addr in addrs
    }


class FlowTable:
    """Accumulates traffic per flow. Fed by the sniffer thread, drained by the agent."""

    def __init__(self, local_ips: set[str], max_flows: int = 50_000):
        self._local_ips = local_ips
        self._max_flows = max_flows
        self._flows: dict[FlowKey, FlowCounters] = {}
        self._dropped = 0
        self._lock = threading.Lock()

    def add(self, protocol: str, src: tuple[str, int], dst: tuple[str, int], size: int) -> None:
        """Count one packet under its flow, oriented as local -> remote."""
        with self._lock:
            outbound = self._is_outbound(protocol, src, dst)
            local, remote = (src, dst) if outbound else (dst, src)
            key = (protocol, *local, *remote)
            counters = self._flows.get(key)
            if counters is None:
                if len(self._flows) >= self._max_flows:
                    self._dropped += 1
                    return
                counters = self._flows[key] = FlowCounters()
            if outbound:
                counters.bytes_sent += size
                counters.packets_sent += 1
            else:
                counters.bytes_received += size
                counters.packets_received += 1

    def _is_outbound(self, protocol: str, src: tuple[str, int], dst: tuple[str, int]) -> bool:
        src_local, dst_local = src[0] in self._local_ips, dst[0] in self._local_ips
        if src_local != dst_local:
            return src_local
        # Loopback, or traffic between two other hosts: direction is arbitrary, so
        # keep whichever orientation this flow was first seen in.
        return (protocol, *dst, *src) not in self._flows

    def drain(self) -> dict[FlowKey, FlowCounters]:
        with self._lock:
            flows, self._flows = self._flows, {}
            dropped, self._dropped = self._dropped, 0
        if dropped:
            logger.warning("flow table full, %d packets were not counted", dropped)
        return flows


class PcapSource:
    def __init__(self, agent_id: str, interface: str = "", bpf_filter: str = ""):
        self._agent_id = agent_id
        self._interface = interface
        self._filter = bpf_filter
        self._table = FlowTable(local_addresses())
        self._capture = None
        self._sniffer = None
        self._kernel_drops = 0

    def start(self) -> None:
        # Opened here rather than by the sniffer thread, so that a missing privilege or
        # interface stops the agent instead of leaving it reporting nothing.
        try:
            self._capture = open_capture(self._interface, self._filter)
        except Exception as exc:
            raise RuntimeError(
                "could not start packet capture (needs libpcap and root/CAP_NET_RAW on "
                f"Linux, Npcap on Windows): {exc}"
            ) from exc

        from scapy.sendrecv import AsyncSniffer

        self._sniffer = AsyncSniffer(
            opened_socket=self._capture, prn=self._on_packet, store=False
        )
        self._sniffer.start()
        logger.info("packet capture started on %s", self._capture.iface)

    def _on_packet(self, packet) -> None:
        from scapy.layers.inet import IP, TCP, UDP
        from scapy.layers.inet6 import IPv6

        if IP in packet:
            ip = packet[IP]
        elif IPv6 in packet:
            ip = packet[IPv6]
        else:
            return
        if TCP in ip:
            protocol, l4 = "tcp", ip[TCP]
        elif UDP in ip:
            protocol, l4 = "udp", ip[UDP]
        else:
            return
        self._table.add(protocol, (ip.src, l4.sport), (ip.dst, l4.dport), _ip_length(ip))

    def sample(self) -> None:
        pass  # The sniffer thread observes continuously.

    def drain(self) -> list[flow_pb2.FlowRecord]:
        if self._sniffer is not None and not self._sniffer.thread.is_alive():
            raise RuntimeError("packet capture stopped unexpectedly")
        self._report_kernel_drops()

        flows = self._table.drain()
        if not flows:
            return []

        owners = self._owners()
        now = int(time.time())
        records = []
        for key, counters in flows.items():
            protocol, src_ip, src_port, dst_ip, dst_port = key
            # Fall back to the listening/unconnected socket on the same port: that is
            # the only entry a UDP server or an already-closed connection has.
            owner = owners.get(key) or owners.get((protocol, "", src_port, "", 0))
            exact = key in owners
            records.append(
                flow_pb2.FlowRecord(
                    src_ip=src_ip,
                    src_port=src_port,
                    dst_ip=dst_ip,
                    dst_port=dst_port,
                    protocol=protocol,
                    status=owner.status if exact else "NONE",
                    process_name=owner.process_name if owner else "",
                    pid=owner.pid if owner else 0,
                    timestamp_unix=now,
                    agent_id=self._agent_id,
                    bytes_sent=counters.bytes_sent,
                    bytes_received=counters.bytes_received,
                    packets_sent=counters.packets_sent,
                    packets_received=counters.packets_received,
                )
            )
        return records

    def _report_kernel_drops(self) -> None:
        if self._capture is None:
            return
        total = dropped_by_kernel(self._capture)
        if total > self._kernel_drops:
            logger.warning(
                "capture fell behind: %d packets were not counted (narrow PCAP_FILTER)",
                total - self._kernel_drops,
            )
            self._kernel_drops = total

    def _owners(self) -> dict[FlowKey, flow_pb2.FlowRecord]:
        """Index the connection table so captured flows can be tied to a process."""
        owners: dict[FlowKey, flow_pb2.FlowRecord] = {}
        try:
            connections = capture_flows(self._agent_id)
        except psutil.Error:
            logger.warning("connection table unavailable, sending flows without process info")
            return owners
        for c in connections:
            if c.dst_ip:
                # Dual-stack sockets list IPv4 peers as ::ffff:a.b.c.d; packets don't.
                src_ip, dst_ip = (ip.removeprefix("::ffff:") for ip in (c.src_ip, c.dst_ip))
                owners[(c.protocol, src_ip, c.src_port, dst_ip, c.dst_port)] = c
            else:
                owners[(c.protocol, "", c.src_port, "", 0)] = c
        return owners

    def close(self) -> None:
        if self._sniffer is None:
            return
        if self._sniffer.running:
            self._sniffer.stop(join=False)
        self._sniffer.thread.join(timeout=2)
        # Freeing the capture while the thread still reads from it would crash.
        if not self._sniffer.thread.is_alive():
            self._capture.close()


def _ip_length(ip) -> int:
    """Bytes on the wire at the IP layer, excluding any Ethernet padding."""
    if ip.version == 6:
        declared = ip.plen + 40 if ip.plen else 0
    else:
        declared = ip.len or 0
    # Segmentation offload can leave the length field as 0 on captured packets.
    return declared or len(ip)
