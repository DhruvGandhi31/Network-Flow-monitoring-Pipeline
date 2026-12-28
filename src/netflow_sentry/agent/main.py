"""Agent entrypoint."""

from __future__ import annotations

import logging
import signal

from netflow_sentry.agent.collector_client import FlowStreamer
from netflow_sentry.common.config import AgentConfig

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def main() -> None:
    streamer = FlowStreamer(AgentConfig.from_env())
    # Ctrl+C, and the SIGTERM sent by `docker stop`, systemd and Kubernetes.
    signal.signal(signal.SIGINT, lambda *_: streamer.stop())
    signal.signal(signal.SIGTERM, lambda *_: streamer.stop())
    streamer.run()


if __name__ == "__main__":
    main()
