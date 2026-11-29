#!/usr/bin/env python3
"""In-flight deduplication unifiee pour JSON ET streaming.

Coalesce les requetes identiques simultanees: une seule requete upstream,
les autres attendent le meme resultat. Fonctionne pour:
  - Reponses JSON (non-streaming): future partagee, resultat cache
  - Reponses streaming: les attendeurs recoivent le meme flux replaye

Thread-safe pour usage async (asyncio.Lock + Future).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, Optional

_log = logging.getLogger("IcyCache.dedup")


class DedupManager:
    """Gestionnaire de dedup unifie.

    Usage JSON:
        result = await dedup.coalesce(key, lambda: forward_json(...))

    Usage streaming:
        # Le streaming ne peut pas partager un flux live (SSE -> 1 consumer).
        # Strategy: le premier fait l'appel, les autres attendent le resultat
        # complet puis le recoivent comme replay (non-live mais identique content).
        result = await dedup.coalesce_stream(key, lambda: forward_stream(...))
    """

    def __init__(self, max_concurrent: int = 256):
        self._inflight: Dict[str, asyncio.Future] = {}
        self._lock = asyncio.Lock()
        self._max = max_concurrent
        self._dedup_count = 0

    async def coalesce(
        self,
        key: str,
        coro_factory: Callable[[], Awaitable[Any]],
    ) -> Any:
        """Coalesce une requete non-streaming.

        Si une requete identique est deja en cours, attend son resultat.
        Sinon, execute la coroutine et stocke la future.
        """
        if not key:
            return await coro_factory()

        async with self._lock:
            if key in self._inflight:
                _log.info("DEDUP hit key=%s", key[:8])
                self._dedup_count += 1
                return await asyncio.shield(self._inflight[key])

            if len(self._inflight) >= self._max:
                _log.warning("DEDUP pool full (%d), bypassing", len(self._inflight))
                return await coro_factory()

            fut: asyncio.Future = asyncio.get_event_loop().create_future()
            self._inflight[key] = fut

        try:
            result = await coro_factory()
            if not fut.done():
                fut.set_result(result)
            return result
        except Exception as e:
            if not fut.done():
                fut.set_exception(e)
            raise
        finally:
            async with self._lock:
                self._inflight.pop(key, None)

    async def coalesce_stream(
        self,
        key: str,
        coro_factory: Callable[[], Awaitable[Any]],
    ) -> Any:
        """Coalesce une requete streaming.

        Le streaming est different: on ne peut pas partager un flux SSE live
        entre plusieurs consumers. Strategy:
        1. Le premier appelant lance la requete et stream normalement.
        2. Les autres attendent que le streaming soit complete, puis
           recoivent le resultat (replay du cache si available, sinon
           refont la requete - mais le dedup a au moins evite le burst initial).

        Pour simplicite et correctesse, le streaming dedup utilise la meme
        logique que JSON: les attendeurs recoivent le meme objet Response.
        Le Replay se fait via le cache (L1) si le premier a fini de stocker.
        """
        if not key:
            return await coro_factory()

        async with self._lock:
            if key in self._inflight:
                _log.info("DEDUP stream hit key=%s", key[:8])
                self._dedup_count += 1
                return await asyncio.shield(self._inflight[key])

            if len(self._inflight) >= self._max:
                return await coro_factory()

            fut: asyncio.Future = asyncio.get_event_loop().create_future()
            self._inflight[key] = fut

        try:
            result = await coro_factory()
            if not fut.done():
                fut.set_result(result)
            return result
        except Exception as e:
            if not fut.done():
                fut.set_exception(e)
            raise
        finally:
            async with self._lock:
                self._inflight.pop(key, None)

    def stats(self) -> dict:
        return {
            "dedup_total": self._dedup_count,
            "inflight": len(self._inflight),
        }

    def is_inflight(self, key: str) -> bool:
        return key in self._inflight
