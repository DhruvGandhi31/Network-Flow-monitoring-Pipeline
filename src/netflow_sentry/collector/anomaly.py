"""Flags batches whose size is unusual for the agent that sent them.

Each agent gets its own baseline: an exponentially weighted mean and variance
of records per batch. A batch is scored against the baseline as it was *before*
that batch, then folded in. State is a few numbers per agent, and there is no
training step.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass


@dataclass(frozen=True)
class Score:
    baseline: float
    zscore: float
    kind: str = ""  # "spike", "drop", or "" when normal


@dataclass
class _Baseline:
    mean: float
    variance: float = 0.0
    batches: int = 1


class AnomalyDetector:
    def __init__(self, threshold: float = 4.0, alpha: float = 0.1, warmup_batches: int = 12):
        if threshold <= 0:
            raise ValueError("anomaly threshold must be greater than 0")
        if not 0 < alpha < 1:
            raise ValueError("anomaly alpha must be between 0 and 1")
        self._threshold = threshold
        self._alpha = alpha
        self._warmup = warmup_batches
        self._baselines: dict[str, _Baseline] = {}
        self._lock = threading.Lock()

    def observe(self, agent_id: str, value: float) -> Score:
        """Score one batch size and update the agent's baseline with it."""
        with self._lock:
            state = self._baselines.get(agent_id)
            if state is None:
                self._baselines[agent_id] = _Baseline(mean=value)
                return Score(baseline=value, zscore=0.0)

            baseline = state.mean
            # A very steady agent has almost no variance, which would turn a change of
            # one or two connections into a huge score. Assume at least 5% / 1 record.
            std = max(math.sqrt(state.variance), 0.05 * baseline, 1.0)
            zscore = (value - baseline) / std

            warmed_up = state.batches >= self._warmup
            kind = ""
            if warmed_up and abs(zscore) > self._threshold:
                kind = "spike" if zscore > 0 else "drop"

            # Limit how far one outlier can drag the baseline. A lasting change in
            # level is still learned within a few batches, so it alerts and then clears.
            delta = value - baseline
            if warmed_up:
                limit = self._threshold * std
                delta = max(-limit, min(limit, delta))
            state.mean += self._alpha * delta
            state.variance = (1 - self._alpha) * (state.variance + self._alpha * delta**2)
            state.batches += 1
            return Score(baseline=baseline, zscore=zscore, kind=kind)


def build_detector(threshold: float, alpha: float, warmup_batches: int) -> AnomalyDetector | None:
    """Return a detector, or None when ANOMALY_THRESHOLD=0 disables it."""
    if threshold == 0:
        return None
    return AnomalyDetector(threshold, alpha, warmup_batches)
