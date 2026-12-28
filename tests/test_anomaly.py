import pytest

from netflow_sentry.collector.anomaly import AnomalyDetector, build_detector


def _warm(detector, agent="a", value=100, batches=20):
    for i in range(batches):
        detector.observe(agent, value + (i % 3))


def test_steady_traffic_is_not_anomalous():
    detector = AnomalyDetector()
    assert not any(detector.observe("a", 100 + (i % 5)).kind for i in range(200))


@pytest.mark.parametrize(("value", "kind"), [(400, "spike"), (0, "drop")])
def test_sudden_change_is_flagged(value, kind):
    detector = AnomalyDetector()
    _warm(detector)

    score = detector.observe("a", value)

    assert score.kind == kind
    assert score.baseline == pytest.approx(101, abs=1)
    assert (score.zscore > 0) == (kind == "spike")


def test_nothing_is_flagged_during_warmup():
    detector = AnomalyDetector(warmup_batches=5)
    assert [detector.observe("a", v).kind for v in (10, 500, 0, 900)] == ["", "", "", ""]


def test_tiny_change_on_a_constant_agent_is_not_flagged():
    detector = AnomalyDetector()
    for _ in range(50):
        detector.observe("a", 3)
    assert detector.observe("a", 5).kind == ""


def test_lasting_change_becomes_the_new_baseline():
    detector = AnomalyDetector()
    _warm(detector)

    kinds = [detector.observe("a", 400).kind for _ in range(60)]

    assert kinds[0] == "spike"
    assert not any(kinds[30:])


def test_agents_have_independent_baselines():
    detector = AnomalyDetector()
    _warm(detector, "small", 10)
    _warm(detector, "large", 1000)

    assert detector.observe("large", 1000).kind == ""
    assert detector.observe("small", 1000).kind == "spike"


def test_threshold_zero_disables_detection():
    assert build_detector(0, 0.1, 12) is None


@pytest.mark.parametrize("kwargs", [{"threshold": -1}, {"alpha": 0}, {"alpha": 1}])
def test_invalid_settings_are_rejected(kwargs):
    with pytest.raises(ValueError):
        AnomalyDetector(**kwargs)
