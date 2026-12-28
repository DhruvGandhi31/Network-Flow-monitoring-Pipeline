from netflow_sentry.collector import metrics
from netflow_sentry.proto_gen import flow_pb2


def _record(protocol="tcp", status="ESTABLISHED"):
    return flow_pb2.FlowRecord(protocol=protocol, status=status)


def test_record_batch_increments_counters_per_record():
    agent_id = "metrics-test-agent"
    before = metrics.FLOWS_RECEIVED_TOTAL.labels(
        agent_id=agent_id, protocol="tcp", status="ESTABLISHED"
    )._value.get()

    metrics.record_batch(agent_id, [_record(), _record(), _record(status="LISTEN")])

    after_established = metrics.FLOWS_RECEIVED_TOTAL.labels(
        agent_id=agent_id, protocol="tcp", status="ESTABLISHED"
    )._value.get()
    after_listen = metrics.FLOWS_RECEIVED_TOTAL.labels(
        agent_id=agent_id, protocol="tcp", status="LISTEN"
    )._value.get()

    assert after_established == before + 2
    assert after_listen == 1

    assert metrics.LAST_BATCH_SIZE.labels(agent_id=agent_id)._value.get() == 3
    assert (
        metrics.BATCHES_RECEIVED_TOTAL.labels(agent_id=agent_id)._value.get() >= 1
    )


def _connected_agents():
    return metrics.ACTIVE_AGENTS._value.get()


def test_agent_with_two_streams_counts_once_until_both_close():
    before = _connected_agents()
    metrics.agent_connected("two-streams")
    metrics.agent_connected("two-streams")
    assert _connected_agents() == before + 1

    metrics.agent_disconnected("two-streams")
    assert _connected_agents() == before + 1
    metrics.agent_disconnected("two-streams")
    assert _connected_agents() == before


def test_traffic_volume_is_exported_only_when_present():
    metrics.record_batch("snapshot-agent", [_record()])
    metrics.record_batch(
        "pcap-agent",
        [flow_pb2.FlowRecord(protocol="tcp", bytes_sent=100, bytes_received=50, packets_sent=2)],
    )

    exported = {k: c._value.get() for k, c in metrics.BYTES_TOTAL._metrics.items()}
    assert exported[("pcap-agent", "tcp", "sent")] == 100
    assert exported[("pcap-agent", "tcp", "received")] == 50
    assert not any(agent == "snapshot-agent" for agent, _, _ in exported)
    assert metrics.PACKETS_TOTAL.labels("pcap-agent", "tcp", "sent")._value.get() == 2
