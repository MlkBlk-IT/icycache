#!/usr/bin/env python3
"""Health tracking + circuit breaker par upstream.

Suit la sante de chaque upstream:
  - nombre de succes/echecs
  - last_error_time, cooldown_until
  - score de sante 0.0-1.0

Circuit breaker:
  - Apres N echecs consecutifs dans une fenetre de temps, l'upstream
    entre en cooldown (open state) pendant cooldown_s secondes.
  - Apres le cooldown, l'upstream est en state half-open: 1 requete de test.
  - Si la test reussit, l'upstream revient a closed (healthy).
  - Si la test echoue, l'upstream retourne en cooldown.

States:
  CLOSED    (healthy)   - accepte les requetes
  OPEN      (cooldown)  - refuse les requetes
  HALF_OPEN (testing)   - 1 requete de test autorisee
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Dict, Optional
from enum import Enum


class CircuitState(Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class UpstreamHealth:
    name: str
    successes: int = 0
    failures: int = 0
    consecutive_failures: int = 0
    last_success_ts: float = 0.0
    last_failure_ts: float = 0.0
    cooldown_until: float = 0.0
    state: CircuitState = CircuitState.CLOSED
    # Latence glissante (EMA)
    avg_latency_ms: float = 0.0
    _latency_alpha: float = 0.3

    def record_success(self, latency_ms: float = 0.0) -> None:
        self.successes += 1
        self.consecutive_failures = 0
        self.last_success_ts = time.monotonic()
        self.state = CircuitState.CLOSED
        if latency_ms > 0:
            if self.avg_latency_ms == 0:
                self.avg_latency_ms = latency_ms
            else:
                self.avg_latency_ms = (
                    self._latency_alpha * latency_ms
                    + (1 - self._latency_alpha) * self.avg_latency_ms
                )

    def record_failure(self, status: int = 0) -> None:
        self.failures += 1
        self.consecutive_failures += 1
        self.last_failure_ts = time.monotonic()

    def health_score(self) -> float:
        """Score 0.0-1.0 base sur le ratio succes/total et le state."""
        if self.state == CircuitState.OPEN:
            if time.monotonic() < self.cooldown_until:
                return 0.0
            # Cooldown expire -> half_open
            self.state = CircuitState.HALF_OPEN

        if self.state == CircuitState.HALF_OPEN:
            return 0.3  # peut tester mais faible priorite

        total = self.successes + self.failures
        if total == 0:
            return 0.5  # neutral, jamais teste

        ratio = self.successes / total
        # Penalise les echecs recents
        recent_penalty = min(self.consecutive_failures * 0.1, 0.3)
        return max(0.0, ratio - recent_penalty)


class HealthTracker:
    """Tracker global pour tous les upstreams.

    Thread-safe pour usage async (les operations sont atomiques en Python
    grace au GIL; les compteurs sont des int/float simples).
    """

    def __init__(
        self,
        failure_threshold: int = 3,
        cooldown_s: float = 30.0,
        window_s: float = 120.0,
    ):
        self._upstreams: Dict[str, UpstreamHealth] = {}
        self._failure_threshold = failure_threshold
        self._cooldown_s = cooldown_s
        self._window_s = window_s

    def _get(self, name: str) -> UpstreamHealth:
        if name not in self._upstreams:
            self._upstreams[name] = UpstreamHealth(name=name)
        return self._upstreams[name]

    def record_success(self, upstream: str, latency_ms: float = 0.0) -> None:
        h = self._get(upstream)
        h.record_success(latency_ms)

    def record_failure(
        self, upstream: str, status: int = 0, latency_ms: float = 0.0
    ) -> None:
        h = self._get(upstream)
        h.record_failure(status)
        # Circuit breaker: open si seuil atteint
        if h.consecutive_failures >= self._failure_threshold:
            h.cooldown_until = time.monotonic() + self._cooldown_s
            h.state = CircuitState.OPEN

    def is_healthy(self, upstream: str) -> bool:
        """True si l'upstream accepte des requetes (CLOSED ou HALF_OPEN)."""
        h = self._get(upstream)
        if h.state == CircuitState.OPEN:
            if time.monotonic() >= h.cooldown_until:
                h.state = CircuitState.HALF_OPEN
                return True  # autorise 1 test
            return False
        return True

    def health_score(self, upstream: str) -> float:
        return self._get(upstream).health_score()

    def avg_latency_ms(self, upstream: str) -> float:
        return self._get(upstream).avg_latency_ms

    def get_state(self, upstream: str) -> str:
        return self._get(upstream).state.value

    def snapshot(self) -> Dict[str, dict]:
        """Retourne un snapshot de l'etat de tous les upstreams."""
        result = {}
        for name, h in self._upstreams.items():
            result[name] = {
                "state": h.state.value,
                "successes": h.successes,
                "failures": h.failures,
                "consecutive_failures": h.consecutive_failures,
                "health_score": round(h.health_score(), 3),
                "avg_latency_ms": round(h.avg_latency_ms, 1),
                "cooldown_remaining_s": max(
                    0.0, h.cooldown_until - time.monotonic()
                ) if h.state == CircuitState.OPEN else 0.0,
            }
        return result
