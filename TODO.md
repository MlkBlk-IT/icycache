# TODO — IcyCache

> One file, one place: this TODO.md (repo root) is the single backlog for IcyCache.
> English, timestamped. Product is marked **RETIRED** in the project docs (do not launch /
> reconnect unless an explicit « un-retire » decision is taken). Items below are recorded work only.

## Done — 2026-12-06 (v0.7.0)
- [x] Fix 1 — Remove contradictory semantic config keys (`enable_semantic` / `semantic_threshold`)
      from `config/icycache.gateway.json` (section `cache` and root); point to `config/semantic_cache.json`
      as single source of truth.
- [x] Fix 2 — Unify semantic config resolution across HTTP gateway and MCP server via
      `src/icy_semantic.py::resolve_semantic_cfg(gateway_cache, config_file)` (`env > semantic_cache.json > fallback`,
      aligned `relax=0.82` and local Qdrant path `D:/IcyCache/db/qdrant_local`).
- [x] Fix 3 — Wire real upstream latency (`time.perf_counter()`) into `_HEALTH.record_success(..., latency_ms=...)`
      in `src/server.py` (JSON + streaming) and `src/icy_fallback.py`, activating the router's `latency: 0.30` weight
      (verified: `250.0 ms -> latency_score=0.95`).
- [x] Fix 4 — Add `events` retention (`EVENTS_RETENTION_DAYS=30`, `EVENTS_MAX_ROWS=500000`), write-path janitor,
      7-day `agent_events` purge, `vacuum_db()`, and `POST /api/events-purge` (`X-IcyCache-Confirm: FORCE_DELETE`);
      remove `COUNT(*)` from `/api/live` SSE tick (`MAX(id)` only).
- [x] Fix 5 — Wire in-flight streaming deduplication (`coalesce_stream()` + `record_dedup()`) via a per-key
      shared `asyncio.Event` set inside `forward_stream` after `CACHE.set`, plus fix 3 pre-existing dedup bugs
      (coroutine-vs-factory crash, premature stream-done signal, unbounded `_buffered()`).
- [x] Add permanent isolated regression test `tests/test_dedup_stream.py` (streaming + JSON dedup, 133 tests passing).
- [x] Release v0.7.0 with `CHANGELOG.md`, updated `PROGRESS.md`, `README.md`, and clean working tree.

## Done — 2026-11-29
- [x] CCR (Compress-Cache-Retrieve) store: `_ccr_compress`/`_ccr_decompress` (zlib) +
      `_CCR_COMPRESS_THRESHOLD` (8192) + `ccr_recover(id)` in `src/icy_cache_store.py`.
      Verified runtime: `20000 -> 44 bytes`, roundtrip identical (`ITEM2_CCR_OK`).
- [x] Provider-native cache controls (already present, verified): `src/prefix_proxy.py`
      injects Anthropic `cache_control` (<=4 breakpoints) + OpenAI `prompt_cache_key`,
      with per-upstream prefix policy and metadata/metrics.

## Open
- [ ] CCR: expose `ccr_recover` as an MCP tool (currently library-level) so an agent can
      retrieve a compressed payload by id without reading the whole store.
- [ ] CCR: cap the compressed store (LRU/size) and document the threshold rationale.

## Legacy remains (from prior audit — 2026-11-28)
- [ ] Mega-improvement: take the TTL `DELETE` + full `COUNT(*)` out of every write
      (`src/icy_cache_store.py`) — periodic janitor + maintained counter + LRU eviction.
- [ ] Keep global `CacheStore` lock refactor on backlog (`src/icy_cache_store.py` still uses a global lock).
- [x] Unify semantic config across gateway & MCP (`config/semantic_cache.json` + `resolve_semantic_cfg()`).
      *(Note: `icycache.json` vs `icycache.gateway.json` `max_entries` alignment remains optional.)*
- [x] Retention + `VACUUM` on `events` + remove `COUNT(*)` from `/api/live` SSE tick (`src/icy_core.py`, `src/server.py`).
- [ ] Tool cache: 2 entries / 1 hit measured — the real agentic lever; extend (read allowlist).
- [ ] Update dashboard with per-hit-type metrics (`PROGRESS.md` updated in v0.7.0).
- [x] Root cleanup: 9 ad-hoc Python scripts (`verify*.py`, `extract*.py`, `update_dash*.py`).
- [x] Uncommitted files in the working tree — triaged and committed in v0.7.0.
