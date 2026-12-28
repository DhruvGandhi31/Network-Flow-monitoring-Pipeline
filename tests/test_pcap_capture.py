import subprocess
import sys
from unittest.mock import patch

import pytest

from netflow_sentry.agent.pcap_capture import FlowTable, PcapSource
from netflow_sentry.proto_gen import flow_pb2

LOCAL, REMOTE = ("10.0.0.1", 5000), ("93.184.216.34", 443)
KEY = ("tcp", *LOCAL, *REMOTE)


def test_both_directions_are_counted_under_one_flow():
    table = FlowTable({"10.0.0.1"})
    table.add("tcp", LOCAL, REMOTE, 100)
    table.add("tcp", REMOTE, LOCAL, 1500)
    table.add("tcp", REMOTE, LOCAL, 500)

    flows = table.drain()

    assert list(flows) == [KEY]
    counters = flows[KEY]
    assert (counters.bytes_sent, counters.packets_sent) == (100, 1)
    assert (counters.bytes_received, counters.packets_received) == (2000, 2)


def test_loopback_flow_keeps_the_orientation_it_was_first_seen_in():
    table = FlowTable({"127.0.0.1"})
    client, server = ("127.0.0.1", 5000), ("127.0.0.1", 80)
    table.add("tcp", client, server, 10)
    table.add("tcp", server, client, 20)

    flows = table.drain()

    assert list(flows) == [("tcp", *client, *server)]


def test_drain_resets_the_table():
    table = FlowTable({"10.0.0.1"})
    table.add("tcp", LOCAL, REMOTE, 100)
    assert table.drain()
    assert table.drain() == {}


def test_table_size_is_bounded(caplog):
    table = FlowTable({"10.0.0.1"}, max_flows=1)
    table.add("tcp", LOCAL, REMOTE, 100)
    table.add("tcp", ("10.0.0.1", 5001), REMOTE, 100)
    table.add("tcp", LOCAL, REMOTE, 100)  # an existing flow is still counted

    assert table.drain()[KEY].bytes_sent == 200
    assert "1 packets were not counted" in caplog.text


@pytest.fixture
def source():
    pytest.importorskip("scapy")
    with patch("netflow_sentry.agent.pcap_capture.local_addresses", return_value={"10.0.0.1"}):
        return PcapSource("agent")


def _drain(source, connections):
    with patch("netflow_sentry.agent.pcap_capture.capture_flows", return_value=connections):
        return source.drain()


def _connection(**kw):
    defaults = {
        "protocol": "tcp",
        "src_ip": "10.0.0.1",
        "src_port": 5000,
        "status": "ESTABLISHED",
        "process_name": "curl",
        "pid": 42,
    }
    return flow_pb2.FlowRecord(**(defaults | kw))


def test_packets_become_records_with_process_info(source):
    from scapy.layers.inet import IP, TCP
    from scapy.layers.l2 import Ether
    from scapy.packet import Raw

    packet = Ether() / IP(src=LOCAL[0], dst=REMOTE[0]) / TCP(sport=5000, dport=443) / Raw(b"x" * 60)
    source._on_packet(Ether(bytes(packet)))

    [record] = _drain(source, [_connection(dst_ip=REMOTE[0], dst_port=443)])

    assert record.bytes_sent == 100  # 20 IP + 20 TCP + 60 payload, no Ethernet header
    assert record.packets_sent == 1
    assert (record.process_name, record.pid, record.status) == ("curl", 42, "ESTABLISHED")


def test_ipv4_mapped_connection_matches_ipv4_packets(source):
    source._table.add("tcp", LOCAL, REMOTE, 100)
    conn = _connection(src_ip="::ffff:10.0.0.1", dst_ip="::ffff:93.184.216.34", dst_port=443)
    assert _drain(source, [conn])[0].process_name == "curl"


def test_udp_flow_falls_back_to_the_socket_bound_to_its_port(source):
    source._table.add("udp", LOCAL, REMOTE, 100)
    [record] = _drain(source, [_connection(protocol="udp", src_ip="0.0.0.0", status="NONE")])
    assert (record.process_name, record.status) == ("curl", "NONE")


def test_non_ip_and_icmp_packets_are_ignored(source):
    from scapy.layers.inet import ICMP, IP
    from scapy.layers.l2 import ARP, Ether

    source._on_packet(Ether() / ARP())
    source._on_packet(Ether() / IP(src="10.0.0.1", dst="10.0.0.2") / ICMP())
    assert _drain(source, []) == []


def test_ipv6_length_includes_the_header(source):
    from scapy.layers.inet import UDP
    from scapy.layers.inet6 import IPv6
    from scapy.packet import Raw

    packet = IPv6(src="2001:db8::1", dst="2001:db8::2") / UDP(sport=1, dport=2) / Raw(b"x" * 10)
    source._on_packet(IPv6(bytes(packet)))
    [record] = _drain(source, [])
    assert record.bytes_sent + record.bytes_received == 58  # 40 IPv6 + 8 UDP + 10


def test_capture_that_cannot_open_is_a_startup_error(source):
    source._interface = "no-such-interface"
    with pytest.raises(RuntimeError, match="could not start packet capture"):
        source.start()


def test_open_capture_registers_the_ethernet_decoder():
    # In a fresh interpreter: the other tests import scapy layers themselves, which
    # would hide a missing import here. Opening may fail (no privileges); that's fine.
    pytest.importorskip("scapy")
    code = (
        "from netflow_sentry.agent.pcap_capture import open_capture\n"
        "try: open_capture('no-such-interface')\n"
        "except Exception: pass\n"
        "from scapy.config import conf; assert conf.l2types[1].__name__ == 'Ether'"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
