# Changelog

All notable changes to **IcyCache** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.7.0] - 2026-12-06

### Fixed

- **Contradictory semantic cache configuration (`config/icycache.gateway.json`)**: removed conflicting `enable_semantic` and `semantic_threshold` keys from both the `cache` section and root level, replacing them with pointers to `config/semantic_cache.json` as the single source of truth (previously the gateway displayed `false` / `0.85` while `true` / `0.75` were actually applied).
- **Duplicated semantic config resolution across surfaces (`src/icy_semantic.py`, `src/server.py`, `src/mcp_server.py`)**: introduced a single resolver `icy_semantic.resolve_semantic_cfg(gateway_cache, config_file)` with key-by-key precedence (`env > semantic_cache.json > gateway fallback`, no silent overwrites). Both the HTTP gateway and the MCP server now share the same defaults (`relax=0.82`, local Qdrant path `D:/IcyCache/db/qdrant_local`) instead of diverging (`0.97` vs `0.82`, HTTP vs local path).
- **Inert router latency weight (`src/server.py`, `src/icy_fallback.py`)**: measured real upstream latency with `time.perf_counter()` and passed `latency_ms` into `_HEALTH.record_success(upstream, latency_ms=...)` across JSON, streaming, and fallback paths. Previously `avg_latency_ms` stayed at `0`, freezing `latency_score` at `0.5` and neutralizing the `latency: 0.30` router weight (verified: `250.0 ms` → `latency_score = 0.95`).
- **Unbounded `events` growth & SSE `COUNT(*)` overhead (`src/icy_core.py`, `src/server.py`)**:
  - Added retention (`EVENTS_RETENTION_DAYS = 30`), row cap (`EVENTS_MAX_ROWS = 500_000`), write-path janitor, in-memory row counter, 7-day purge for `agent_events`, and `vacuum_db()`.
  - Replaced `SELECT COALESCE(MAX(id), 0), COUNT(*) FROM events` in the `/api/live` 0.7s SSE tick with `MAX(id)` only.
  - Added `POST /api/events-purge` guarded by header `X-IcyCache-Confirm: FORCE_DELETE`.
- **In-flight streaming deduplication wired end-to-end (`src/icy_dedup.py`, `src/server.py`)**:
  - Wired `DedupManager.coalesce_stream()` and `record_dedup()` into the streaming path.
  - Leader streams live (`live-stream`) and signals completion via a per-key shared `asyncio.Event` (`done_event(key)`) **inside** `forward_stream`'s generator **after** `CACHE.set`; followers wait on that event and replay the cached SSE entry (`dedup-replay`) with **0** extra upstream calls.
- **Additional bugs found and fixed during audit**:
  1. `_dedup_json` / `_dedup_stream` previously took a coroutine object instead of a coroutine factory, crashing concurrent callers with `cannot reuse already awaited coroutine`.
  2. Stream-completion signaling previously fired when `forward_stream` returned (before the stream finished and before `CACHE.set`), causing followers to read an empty cache and issue duplicate upstream calls.
  3. Removed unbounded `_buffered()` stream buffering (RAM growth risk).

### Added

- Permanent isolated regression test suite `tests/test_dedup_stream.py` covering concurrent streaming deduplication (5 concurrent identical streams → 1 upstream call, 1 `live-stream` + 4 `dedup-replay`, consuming SSE bodies inside each client task) and concurrent JSON deduplication (`5 → 1`).

### Verified

- Full test suite: `133 passed, 0 failed, 0 warnings` (`pytest tests -q`).
- Runtime config resolution: `enabled=True threshold=0.75 relax=0.82 qdrant=D:/IcyCache/db/qdrant_local`.
- Latency routing signal: `avg_latency_ms=250.0` → `latency_score=0.95`.
- Retention constants: `EVENTS_RETENTION_DAYS=30`, `EVENTS_MAX_ROWS=500000`.

## [0.6.0] - 2026-11-29

### Added

- **CCR (Compress-Cache-Retrieve) store** in `src/icy_cache_store.py`: zlib compression (`_ccr_compress` / `_ccr_decompress`) gated by `_CCR_COMPRESS_THRESHOLD = 8192` bytes, with `ccr_recover(id)` on-demand recovery (`20,000 -> 44 bytes` verified roundtrip).

## [0.5.0] - 2026-11-28

### Added

- Contextual cache (L2) via `icy_normalize.cache_key_contextual()`, per-upstream prefix cache policy (`prefix_cache.modes`), Anthropic 4-breakpoint cap, system-prompt filter in semantic scope, bounded semantic indexing pool, and `X-IcyCache-Hit-Type` / `X-IcyCache-Saved-Tokens` headers.

## [0.4.0] - 2026-11-03

### Added

- Multilingual anchor engine (`src/icy_lang.py` + `config/lang_profiles.json`, 24 languages), shared number normalization, restored MCP entity guard, and runnable `pytest` suite (`84` tests passing).
