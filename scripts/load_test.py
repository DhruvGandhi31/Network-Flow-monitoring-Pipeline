"""Simulate many agents against a running collector and report ack latency.

The records are synthetic (documentation addresses), but the streams are real: each
simulated agent opens its own connection and waits for the ack of every batch.

    python scripts/load_test.py <host>:50051 --agents 50 --records 50 --seconds 60

Exits non-zero if any stream fails or any batch isn't acknowledged in full.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import threading
import time

import grpc

from netflow_sentry.proto_gen import flow_pb2, flow_pb2_grpc


def make_records(agent_id: str, count: int) -> list[flow_pb2.FlowRecord]:
    now = int(time.time())
    return [
        flow_pb2.FlowRecord(
            src_ip="192.0.2.10",
            src_port=40000 + i % 20000,
            dst_ip=f"198.51.100.{i % 254 + 1}",
            dst_port=443,
            protocol="tcp",
            status="ESTABLISHED",
            process_name="load-test",
            pid=1000 + i,
            timestamp_unix=now,
            agent_id=agent_id,
        )
        for i in range(count)
    ]


class SimulatedAgent(threading.Thread):
    def __init__(self, agent_id: str, args: argparse.Namespace, start_at: float):
        super().__init__(daemon=True)
        self.agent_id = agent_id
        self.args = args
        self.start_at = start_at
        self.sent = 0
        self.acked = 0
        self.latencies: list[float] = []
        self.error = ""
        self._sent_at = 0.0
        self._acked = threading.Event()

    def _batches(self):
        deadline = self.start_at + self.args.seconds
        due = self.start_at
        while due < deadline:
            time.sleep(max(0.0, due - time.monotonic()))
            batch = flow_pb2.FlowBatch(
                agent_id=self.agent_id,
                batch_timestamp=int(time.time()),
                records=make_records(self.agent_id, self.args.records),
            )
            self._acked.clear()
            self._sent_at = time.monotonic()
            self.sent += 1
            yield batch
            if not self._acked.wait(30):
                return
            due += self.args.interval

    def run(self) -> None:
        # A separate connection per agent, as with real hosts. By default gRPC would
        # share one connection between channels to the same address.
        options = [("grpc.use_local_subchannel_pool", 1)]
        try:
            with grpc.insecure_channel(self.args.collector, options=options) as channel:
                stub = flow_pb2_grpc.FlowCollectorStub(channel)
                for ack in stub.StreamFlows(self._batches()):
                    self.latencies.append(time.monotonic() - self._sent_at)
                    if ack.success and ack.records_received == self.args.records:
                        self.acked += 1
                    self._acked.set()
        except grpc.RpcError as exc:
            self.error = f"{exc.code().name}: {exc.details()}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("collector", help="host:port of the collector")
    parser.add_argument("--agents", type=int, default=50)
    parser.add_argument("--records", type=int, default=50, help="records per batch")
    parser.add_argument("--interval", type=float, default=5.0, help="seconds between batches")
    parser.add_argument("--seconds", type=float, default=60.0)
    args = parser.parse_args()

    # Spread the agents over one interval so they don't all send at the same instant.
    now = time.monotonic()
    agents = [
        SimulatedAgent(f"load-{i:03d}", args, now + args.interval * i / args.agents)
        for i in range(args.agents)
    ]
    for agent in agents:
        agent.start()
    for agent in agents:
        agent.join()

    sent = sum(a.sent for a in agents)
    acked = sum(a.acked for a in agents)
    failed = [a for a in agents if a.error]
    print(f"agents: {args.agents}, failed streams: {len(failed)}")
    print(f"batches: {sent} sent, {acked} acked in full ({acked * args.records} records)")
    latencies = sorted(x * 1000 for a in agents for x in a.latencies)
    if len(latencies) >= 2:
        p95 = statistics.quantiles(latencies, n=20)[-1]
        print(
            f"ack latency ms: median {statistics.median(latencies):.0f}, "
            f"p95 {p95:.0f}, max {latencies[-1]:.0f}"
        )
    for error in sorted({a.error for a in failed}):
        print(f"error: {error}", file=sys.stderr)
    return 1 if failed or acked != sent else 0


if __name__ == "__main__":
    sys.exit(main())
