"""Prometheus-compatible metrics for IcyCache.

Exposes counters, gauges and histograms at /metrics endpoint.
No external dependencies — pure Python text format.
"""

import time
import threading
import logging
from collections import defaultdict

logger = logging.getLogger("icycache.metrics")

_lock = threading.Lock()

# Counters (monotonically increasing)
_counters = defaultdict(float)

# Gauges (current value)
_gauges = defaultdict(float)

# Histograms: {name: {bucket_le: count, "sum": x, "count": n}}
_histograms = defaultdict(lambda: {"buckets": defaultdict(int), "sum": 0.0, "count": 0})

# Default histogram buckets (seconds for latency)
_DEFAULT_BUCKETS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0]


def inc(name: str, value: float = 1.0, labels: dict = None):
    """Increment a counter."""
    key = _label_key(name, labels)
    with _lock:
        _counters[key] += value


def set_gauge(name: str, value: float, labels: dict = None):
    """Set a gauge value."""
    key = _label_key(name, labels)
    with _lock:
        _gauges[key] += value


def observe(name: str, value: float, labels: dict = None, buckets=None):
    """Observe a value for histogram."""
    key = _label_key(name, labels)
    bs = buckets or _DEFAULT_BUCKETS
    with _lock:
        h = _histograms[key]
        h["sum"] += value
        h["count"] += 1
        for b in bs:
            if value <= b:
                h["buckets"][b] += 1
        h["buckets"]["+Inf"] += 1  # always count


def _label_key(name: str, labels: dict = None) -> str:
    if not labels:
        return name
    parts = [f'{k}="{v}"' for k, v in sorted(labels.items())]
    return f"{name}{{{','.join(parts)}}}"


def render_prometheus() -> str:
    """Render all metrics in Prometheus text exposition format."""
    lines = []

    with _lock:
        # Counters
        seen_names = set()
        for key, val in sorted(_counters.items()):
            name = key.split("{")[0]
            if name not in seen_names:
                lines.append(f"# TYPE {name} counter")
                seen_names.add(name)
            lines.append(f"{key} {val}")

        # Gauges
        seen_names = set()
        for key, val in sorted(_gauges.items()):
            name = key.split("{")[0]
            if name not in seen_names:
                lines.append(f"# TYPE {name} gauge")
                seen_names.add(name)
            lines.append(f"{key} {val}")

        # Histograms
        seen_names = set()
        for key, h in sorted(_histograms.items()):
            name = key.split("{")[0]
            if name not in seen_names:
                lines.append(f"# TYPE {name} histogram")
                seen_names.add(name)
            # Buckets
            for b, count in sorted(h["buckets"].items(), key=lambda x: float('inf') if x[0] == "+Inf" else x[0]):
                bucket_label = f'{key}_bucket{{le="{b}"}}'
                lines.append(f"{bucket_label} {count}")
            # Sum and count
            lines.append(f'{key}_sum {h["sum"]}')
            lines.append(f'{key}_count {h["count"]}')

    return "\n".join(lines) + "\n"


# Convenience functions for IcyCache-specific metrics
def record_cache_hit(upstream: str = "", model: str = ""):
    inc("icycache_hits_total", labels={"upstream": upstream, "model": model})


def record_cache_miss(upstream: str = "", model: str = ""):
    inc("icycache_misses_total", labels={"upstream": upstream, "model": model})


def record_request_duration(duration_s: float, upstream: str = "", cache_hit: bool = False):
    labels = {"upstream": upstream}
    observe("icycache_request_duration_seconds", duration_s, labels=labels)


def record_tokens_saved(bytes_saved: int, source: str = "tools"):
    inc("icycache_tokens_saved_bytes_total", bytes_saved, labels={"source": source})


def record_dedup():
    inc("icycache_dedup_requests_total")


def record_429_retry(upstream: str = ""):
    inc("icycache_429_retries_total", labels={"upstream": upstream})


def set_cache_entries(count: int):
    set_gauge("icycache_cache_entries", count)


def set_cache_size_bytes(size: int):
    set_gauge("icycache_cache_size_bytes", size)


def set_cache_hit_rate(rate: float):
    set_gauge("icycache_hit_rate", rate)
