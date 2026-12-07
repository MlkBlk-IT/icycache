"""Tests permanents de deduplication in-flight (streaming SSE et JSON).

Verifie que N requetes concurrentes identiques ne declenchent qu'UN seul appel
upstream :
- streaming : le leader stream en direct (`live-stream`) et ecrit dans le cache ;
  les followers attendent l'evenement de fin de flux puis rejouent depuis le cache
  (`dedup-replay`). Chaque tache cliente consomme son propre corps SSE afin de
  reproduire le pattern reel et d'eviter tout faux dedup ou deadlock.
- JSON : la fabrique de coroutine est executee une seule fois et le resultat est
  partage entre tous les appelants concurrents.

Base SQLite temporaire (`tmp_path`) : la base de production n'est jamais touchee.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

import httpx
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC = PROJECT_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# Si `server` n'est pas encore importe, on l'initialise sur des fichiers temporaires.
if "server" not in sys.modules:
    _BOOT_TMP = Path(tempfile.mkdtemp(prefix="icycache_dedup_boot_"))
    _BOOT_DB = _BOOT_TMP / "cache.db"
    _BOOT_CFG = _BOOT_TMP / "gateway.json"
    _BOOT_CFG.write_text(
        json.dumps({
            "proxy": {"host": "127.0.0.1", "port": 8099, "timeout": 5},
            "gateway": {"host": "127.0.0.1", "port": 8099, "default_upstream": "mock-dedup"},
            "upstreams": {"mock-dedup": {"base_url": "http://127.0.0.1:9", "kind": "openai"}},
            "cache": {"db_path": str(_BOOT_DB), "max_entries": 100, "ttl_seconds": 300},
        }),
        encoding="utf-8",
    )
    os.environ["ICYCACHE_CONFIG"] = str(_BOOT_CFG)
    os.environ["ICYCACHE_DB"] = str(_BOOT_DB)
    os.environ["SEMANTIC_ENABLED"] = "false"

import icy_core  # noqa: E402
import server  # noqa: E402
from icy_cache_store import CacheStore  # noqa: E402
from icy_dedup import DedupManager  # noqa: E402

SSE_BODY = (
    'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
    'data: {"choices":[{"delta":{"content":" world"}}],"usage":{"prompt_tokens":10,"completion_tokens":5}}\n\n'
    'data: [DONE]\n\n'
)


class _FakeSSEResponse:
    status_code = 200
    headers = {"content-type": "text/event-stream"}

    async def aiter_bytes(self):
        for block in SSE_BODY.split("\n\n"):
            if block.strip():
                yield (block + "\n\n").encode("utf-8")

    async def aread(self):
        return b""

    async def aclose(self):
        pass


class _FakeRequest:
    method = "POST"
    headers = {"user-agent": "pytest-dedup-stream"}

    async def json(self):
        return {}


@pytest.mark.asyncio
async def test_concurrent_streaming_requests_coalesce_to_single_upstream_call(tmp_path, monkeypatch):
    """5 requetes streaming identiques concurrentes -> 1 appel upstream, 4 dedup-replay."""
    db_path = str(tmp_path / "dedup_stream.db")
    icy_core.init_db(db_path)

    cache = CacheStore(db_path, max_entries=100, ttl_seconds=300)
    dedup = DedupManager(max_concurrent=64)
    upstreams = dict(server.UPSTREAMS)
    upstreams["mock-dedup"] = {"base_url": "http://127.0.0.1:9", "kind": "openai"}

    monkeypatch.setattr(server, "CACHE", cache)
    monkeypatch.setattr(server, "DB_FILE", db_path)
    monkeypatch.setattr(server, "SEMANTIC", None)
    monkeypatch.setattr(server, "_DEDUP", dedup)
    monkeypatch.setattr(server, "UPSTREAMS", upstreams)

    upstream_calls = {"n": 0}

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def build_request(self, method, url, json=None, headers=None):
            return object()

        async def send(self, req, stream=False):
            upstream_calls["n"] += 1
            await asyncio.sleep(0.1)
            return _FakeSSEResponse()

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    prompt = f"dedup stream test {uuid.uuid4().hex}"
    body = {
        "model": "test-model",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "stream": True,
    }

    async def _one_client():
        # Le client consomme son corps SSE dans sa propre tache (evite deadlock).
        resp = await server.run_llm(
            _FakeRequest(),
            body,
            "/v1/chat/completions",
            "mock-dedup",
            "openai",
            "pytest",
        )
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode("utf-8"))
            await asyncio.sleep(0.01)
        headers = getattr(resp, "headers", {}) or {}
        hit_type = headers.get("x-icycache-hit-type", "live-stream")
        return hit_type, b"".join(chunks).decode("utf-8", "replace")

    results = await asyncio.wait_for(
        asyncio.gather(*[_one_client() for _ in range(5)]),
        timeout=15.0,
    )

    hit_types = [r[0] for r in results]
    bodies = [r[1] for r in results]

    assert upstream_calls["n"] == 1
    assert hit_types.count("live-stream") == 1
    assert hit_types.count("dedup-replay") == 4
    assert dedup.stats() == {"dedup_total": 4, "inflight": 0}
    assert all("hello" in text and "world" in text for text in bodies)
    assert len(set(bodies)) == 1


@pytest.mark.asyncio
async def test_concurrent_json_requests_coalesce_to_single_upstream_call():
    """5 requetes JSON identiques concurrentes -> 1 appel upstream, resultat partage."""
    dedup = DedupManager(max_concurrent=64)
    calls = {"n": 0}
    key = f"json-dedup-{uuid.uuid4().hex}"

    async def _factory():
        calls["n"] += 1
        await asyncio.sleep(0.05)
        return {"ok": True, "key": key}

    results = await asyncio.gather(*[dedup.coalesce(key, _factory) for _ in range(5)])

    assert calls["n"] == 1
    assert len(results) == 5
    assert all(r == results[0] for r in results)
    assert dedup.stats() == {"dedup_total": 4, "inflight": 0}
