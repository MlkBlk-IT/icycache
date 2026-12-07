#!/usr/bin/env python3
"""Fallback/retry intelligent avec chaine de fallback.

Remplace _upstream_post_with_retry (429 seulement, 1 retry, meme upstream).

Features:
  - Retry sur 429, 500, 502, 503, 504, timeout
  - Backoff exponentiel: 1s, 2s, 4s (max 8s)
  - Fallback vers autre upstream si le premier echoue apres retries
  - Integration circuit breaker (via HealthTracker)
  - Max retries par upstream, max fallbacks total

Ne remplace PAS le cache: le fallback intervient uniquement sur MISS
apres que le cache exact et sémantique ont ete consultes.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import httpx

from icy_health import HealthTracker

_log = logging.getLogger("IcyCache.fallback")

# Status codes qui declenchent un retry
RETRYABLE_STATUS = {429, 500, 502, 503, 504}

# Backoff base (secondes), multiplie par 2^n
BACKOFF_BASE = 1.0
BACKOFF_MAX = 8.0
MAX_RETRIES_PER_UPSTREAM = 2
MAX_FALLBACKS = 3


async def _backoff(attempt: int) -> float:
    """Calcule le delai de backoff exponentiel."""
    delay = min(BACKOFF_BASE * (2 ** attempt), BACKOFF_MAX)
    return delay


async def execute_with_fallback(
    primary_upstream: str,
    upstreams_config: Dict[str, Dict[str, Any]],
    request_fn: Callable[[str], Awaitable[Tuple[Optional[httpx.Response], Optional[Exception]]]],
    health: HealthTracker,
    fallback_chain: Optional[List[str]] = None,
    max_retries: int = MAX_RETRIES_PER_UPSTREAM,
    max_fallbacks: int = MAX_FALLBACKS,
) -> Tuple[Optional[httpx.Response], Optional[str], Optional[Exception]]:
    """Execute une requete avec retry + fallback.

    Args:
        primary_upstream: upstream a essayer en premier
        upstreams_config: config des upstreams (pour filtrer par kind)
        request_fn: async fn(upstream_name) -> (response, error)
                     response = httpx.Response si succes (status < 400)
                     error = Exception si echec transport
        health: HealthTracker pour circuit breaker
        fallback_chain: liste ordonnee d'upstreams de fallback
        max_retries: retries par upstream avant de fallback
        max_fallbacks: nombre max d'upstreams de fallback a essayer

    Retourne:
        (response, upstream_utilise, erreur)
        - Succes: (response, upstream, None)
        - Echec total: (None, None, last_error)
    """
    # Construire la chaine: primary + fallbacks
    chain = [primary_upstream]
    if fallback_chain:
        for u in fallback_chain:
            if u not in chain and u in upstreams_config:
                chain.append(u)
    # Limiter
    chain = chain[: 1 + max_fallbacks]

    last_error: Optional[Exception] = None

    for upstream in chain:
        # Circuit breaker check
        if not health.is_healthy(upstream):
            _log.info("FALLBACK: upstream %s unhealthy (circuit open), skipping",
                      upstream)
            continue

        for attempt in range(max_retries + 1):
            try:
                t_call = time.perf_counter()
                response, error = await request_fn(upstream)
                _latency_ms = (time.perf_counter() - t_call) * 1000.0

                if error is not None:
                    last_error = error
                    health.record_failure(upstream)
                    _log.warning(
                        "FALLBACK: %s attempt %d error: %s",
                        upstream, attempt + 1, str(error)[:200],
                    )
                    if attempt < max_retries:
                        delay = await _backoff(attempt)
                        _log.info("FALLBACK: retrying %s in %.1fs", upstream, delay)
                        await asyncio.sleep(delay)
                    continue

                # Verifier le status code
                if response is not None and response.status_code in RETRYABLE_STATUS:
                    health.record_failure(upstream, response.status_code)
                    _log.warning(
                        "FALLBACK: %s returned %d (attempt %d)",
                        upstream, response.status_code, attempt + 1,
                    )
                    last_error = Exception(
                        f"{upstream} returned {response.status_code}"
                    )
                    if attempt < max_retries:
                        delay = await _backoff(attempt)
                        await asyncio.sleep(delay)
                        continue
                    # Retries epuises pour cet upstream -> fallback
                    break

                # Succes!
                if response is not None and response.status_code < 400:
                    health.record_success(upstream, latency_ms=_latency_ms)
                    return response, upstream, None

                # Status non-retryable (4xx autre que 429): retourner tel quel
                if response is not None:
                    # Pas une erreur de sante, mais la latence reste un signal de routing.
                    health.record_success(upstream, latency_ms=_latency_ms)
                    return response, upstream, None

            except Exception as e:
                last_error = e
                health.record_failure(upstream)
                _log.warning(
                    "FALLBACK: %s exception: %s", upstream, str(e)[:200]
                )
                if attempt < max_retries:
                    delay = await _backoff(attempt)
                    await asyncio.sleep(delay)
                continue

        _log.info("FALLBACK: %s exhausted, trying next upstream", upstream)

    _log.error("FALLBACK: all upstreams failed: %s", str(last_error)[:200] if last_error else "unknown")
    return None, None, last_error


def build_fallback_chain(
    primary: str,
    upstreams_config: Dict[str, Dict[str, Any]],
    exclude: Optional[set] = None,
) -> List[str]:
    """Construit une chaine de fallback pour un upstream donne.

    Logique:
    1. Meme kind (openai/anthropic) en priorite
    2. Ordre par proximite (local > cloud)
    3. Exclut l'upstream primaire et les exclus
    """
    exclude = exclude or set()
    exclude.add(primary)

    primary_kind = upstreams_config.get(primary, {}).get("kind", "openai")

    # Upstreams locaux d'abord, puis cloud, meme kind
    local = []
    cloud = []

    for name, cfg in upstreams_config.items():
        if name in exclude:
            continue
        if name.startswith("_"):
            continue
        kind = cfg.get("kind", "openai")
        if kind != primary_kind:
            continue
        base_url = cfg.get("base_url", "")
        is_local = "127.0.0.1" in base_url or "localhost" in base_url
        if is_local:
            local.append(name)
        else:
            cloud.append(name)

    return local + cloud
