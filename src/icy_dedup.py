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
import time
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
        # Registre partage des evenements de FIN DE FLUX, par cle.
        # Le leader y publie son event ; les followers l'attendent avant de
        # reconsulter le cache. Necessaire parce que le cache n'est ecrit
        # qu'APRES la fin du streaming : un follower qui relit trop tot
        # trouve une cache vide et refait un appel upstream complet.
        self._done_events: Dict[str, asyncio.Event] = {}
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
                try:
                    from icy_metrics import record_dedup
                    record_dedup()
                except Exception:
                    pass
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

    def done_event(self, key: str) -> asyncio.Event:
        """Evenement de fin de flux PARTAGE par cle (leader -> followers).

        L'evenement est set par le leader APRES le CACHE.set : un follower
        qui attend cet evenement sait que la reponse est en cache et peut
        la rejouer sans appel upstream.

        Un SEUL event par cle : leader et followers doivent partager le meme
        objet, sinon le follower attend un event que personne ne set.
        """
        ev = self._done_events.get(key)
        if ev is None:
            ev = asyncio.Event()
            self._done_events[key] = ev
        return ev


    async def coalesce_stream(
        self,
        key: str,
        coro_factory: Callable[[], Awaitable[Any]],
        follower_factory: Optional[Callable[[], Awaitable[Any]]] = None,
    ) -> Any:
        """Coalesce une requete streaming.

        Le streaming ne peut PAS partager un flux SSE live : un generateur
        asynchrone n'est consommable qu'une seule fois. Partager l'objet
        StreamingResponse lui-meme aurait donc casse le second client (il
        recevait un flux vide).

        Strategie retenue :
          1. Le leader (premier appelant) stream normalement en direct.
          2. Les followers attendent la fin du leader, puis appellent
             `replay_factory` : il reconsulte le CACHE et sert la reponse
             mise en cache par le leader (replay SSE depuis l'entree cachee).
             Si le replay echoue ou si la reponse n'etait pas cacheable,
             le follower retombe sur `coro_factory` (appel upstream propre).

        L'effet net : un burst de N requetes identiques declenche UN seul
        appel upstream (le leader) ; les followers sont servis par le cache.
        C'est le seul schema correct sans bufferiser les flux en memoire.
        """
        if not key:
            return await coro_factory()

        leader = None
        async with self._lock:
            if key in self._inflight:
                _log.info("DEDUP stream hit key=%s", key[:8])
                self._dedup_count += 1
                try:
                    from icy_metrics import record_dedup
                    record_dedup()
                except Exception:
                    pass
                leader = self._inflight.get(key)
            elif len(self._inflight) >= self._max:
                return await coro_factory()
            else:
                fut: asyncio.Future = asyncio.get_event_loop().create_future()
                self._inflight[key] = fut
                # Pas d'event placeholder ici : l'event de fin de flux est
                # publie par le LEADER (publish_done_event). Un placeholder
                # serait attendu par les followers alors que le leader
                # remplacerait l'event : ils attendraient un event jamais set.

        if leader is not None:
            # Attendre la fin du leader (sans hold du lock).
            try:
                await asyncio.shield(leader)
            except Exception:
                pass
            # Le follower attend la fin REELLE du flux leader (donc l'ecriture
            # cache) via l'evenement partage, puis rejoue depuis le cache.
            # Sans cette attente, il relait le cache avant l'ecriture et
            # refaisait un appel upstream complet : le dedup sans effet.
            if follower_factory is not None:
                try:
                    return await follower_factory()
                except Exception:
                    _log.debug("DEDUP stream follower failed", exc_info=True)
            # Pas de follower_factory -> appel propre.
            return await coro_factory()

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
            # NE PAS purger _done_events ici : le leader vient de RENDRE la
            # Response, mais son flux n'est pas encore consomme et le cache
            # n'est pas encore ecrit. Les followers ont besoin de l'event..

    def stats(self) -> dict:
        return {
            "dedup_total": self._dedup_count,
            "inflight": len(self._inflight),
        }

    def is_inflight(self, key: str) -> bool:
        return key in self._inflight
