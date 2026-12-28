"""Agent and collector talking over a real gRPC connection on localhost."""

import threading
import time

import grpc
import pytest

from netflow_sentry.agent import collector_client
from netflow_sentry.agent.collector_client import FlowStreamer
from netflow_sentry.collector import metrics
from netflow_sentry.collector.anomaly import AnomalyDetector
from netflow_sentry.collector.server import FlowCollectorServicer, build_server
from netflow_sentry.common.config import AgentConfig
from netflow_sentry.proto_gen import flow_pb2, flow_pb2_grpc


class FakeSource:
    def __init__(self, records=2):
        self.records, self.samples, self.closed = records, 0, False

    def start(self):
        pass

    def sample(self):
        self.samples += 1

    def drain(self):
        return [flow_pb2.FlowRecord(protocol="tcp", status="LISTEN")] * self.records

    def close(self):
        self.closed = True


def _wait_for(condition, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


def _batches(agent_id):
    return metrics.BATCHES_RECEIVED_TOTAL.labels(agent_id=agent_id)._value.get()


@pytest.fixture
def start_collector():
    servers = []

    def start(port=0, max_streams=4, **kw):
        server = build_server(FlowCollectorServicer(**kw), max_streams)
        bound = server.add_insecure_port(f"127.0.0.1:{port}")
        server.start()
        servers.append(server)
        return server, bound

    yield start
    for server in servers:
        server.stop(0).wait()


@pytest.fixture
def start_agent(monkeypatch):
    monkeypatch.setattr(collector_client, "RECONNECT_INITIAL_SECONDS", 0.05)
    running = []

    def start(agent_id, port, flush=0.05, source=None):
        config = AgentConfig(agent_id, f"127.0.0.1:{port}", batch_flush_seconds=flush,
                             reconnect_max_seconds=0.2)
        streamer = FlowStreamer(config, source or FakeSource())
        thread = threading.Thread(target=streamer.run, daemon=True)
        thread.start()
        running.append((streamer, thread))
        return streamer, thread

    yield start
    for streamer, thread in running:
        streamer.stop()
        thread.join(5)


def test_agent_reconnects_after_collector_restart(start_collector, start_agent):
    server, port = start_collector()
    _, thread = start_agent("reconnect-agent", port)
    assert _wait_for(lambda: _batches("reconnect-agent") >= 2)

    server.stop(0).wait()
    before = _batches("reconnect-agent")
    time.sleep(0.3)
    assert thread.is_alive()

    start_collector(port=port)
    assert _wait_for(lambda: _batches("reconnect-agent") >= before + 2)


def test_stop_ends_run_promptly_and_closes_the_source(start_collector, start_agent):
    _, port = start_collector()
    source = FakeSource()
    streamer, thread = start_agent("stop-agent", port, flush=60, source=source)
    assert _wait_for(lambda: _batches("stop-agent") >= 1)

    streamer.stop()
    thread.join(3)

    assert not thread.is_alive()
    assert source.closed


def test_active_agents_follows_open_streams(start_collector, start_agent):
    _, port = start_collector(detector=AnomalyDetector())
    streamer, _ = start_agent("come-and-go", port)
    assert _wait_for(lambda: metrics.ACTIVE_AGENTS._value.get() == 1)
    assert ("come-and-go",) in metrics.LAST_BATCH_SIZE._metrics

    streamer.stop()

    assert _wait_for(lambda: metrics.ACTIVE_AGENTS._value.get() == 0)
    assert ("come-and-go",) not in metrics.LAST_BATCH_SIZE._metrics
    assert ("come-and-go",) not in metrics.FLOW_ZSCORE._metrics


def test_streams_beyond_the_limit_are_refused(start_collector, start_agent):
    _, port = start_collector(max_streams=1)
    start_agent("first", port)
    assert _wait_for(lambda: _batches("first") >= 1)

    with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
        stub = flow_pb2_grpc.FlowCollectorStub(channel)
        with pytest.raises(grpc.RpcError) as error:
            next(stub.StreamFlows(iter([flow_pb2.FlowBatch(agent_id="second")])))
    assert error.value.code() == grpc.StatusCode.RESOURCE_EXHAUSTED


def test_captures_more_often_than_it_sends():
    config = AgentConfig("a", "unused", capture_interval_seconds=0.05, batch_flush_seconds=0.3)
    source = FakeSource()
    done = threading.Event()
    batches = FlowStreamer(config, source)._batch_generator(done)

    next(batches)
    assert source.samples == 1
    next(batches)
    assert source.samples >= 4


def test_capture_failure_sends_an_empty_batch():
    class BrokenSource(FakeSource):
        def drain(self):
            raise OSError("boom")

    streamer = FlowStreamer(AgentConfig("a", "unused"), BrokenSource())
    assert len(next(streamer._batch_generator(threading.Event())).records) == 0
