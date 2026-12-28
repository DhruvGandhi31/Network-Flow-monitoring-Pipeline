import pytest

from netflow_sentry.common.config import AgentConfig, CollectorConfig


def test_from_env_defaults_match_dataclass_defaults(monkeypatch):
    # Defaults are written twice (dataclass fields and from_env); keep them equal.
    for name in ("GRPC_PORT", "METRICS_PORT", "MAX_AGENT_STREAMS", "ARCHIVE_BUCKET",
                 "ARCHIVE_LOCAL_DIR", "ARCHIVE_FLUSH_SECONDS", "ARCHIVE_MAX_BUFFERED_RECORDS",
                 "ANOMALY_THRESHOLD", "ANOMALY_ALPHA", "ANOMALY_WARMUP_BATCHES",
                 "COLLECTOR_ADDRESS", "CAPTURE_INTERVAL_SECONDS", "BATCH_FLUSH_SECONDS",
                 "CAPTURE_MODE", "PCAP_INTERFACE", "PCAP_FILTER", "RECONNECT_MAX_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENT_ID", "a")

    assert CollectorConfig.from_env() == CollectorConfig()
    assert AgentConfig.from_env() == AgentConfig("a", "localhost:50051")


@pytest.mark.parametrize(
    ("name", "value"),
    [("CAPTURE_MODE", "tcpdump"), ("BATCH_FLUSH_SECONDS", "0"), ("CAPTURE_INTERVAL_SECONDS", "-1")],
)
def test_invalid_agent_settings_are_rejected(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        AgentConfig.from_env()
