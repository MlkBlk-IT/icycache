# TODO — IcyCache

> One file, one place: this TODO.md (repo root) is the single backlog for IcyCache.
> English, timestamped. Product is marked **RETIRED** in the project docs (do not launch /
> reconnect unless an explicit « un-retire » decision is taken). Items below are recorded work only.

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
- [ ] Unify the 3 inconsistent configs (`icycache.json` / `icycache.gateway.json` /
      `semantic_cache.json`: max_entries 200000 vs 50000, enable_semantic true/false/true,
      thresholds 0.80/0.95/0.75).
- [ ] Move the global `CacheStore` lock out; retention + `VACUUM` on `events`; TTL janitor.
- [ ] Tool cache: 2 entries / 1 hit measured — the real agentic lever; extend (read allowlist).
- [ ] Update PROGRESS.md + dashboard with per-hit-type metrics.
- [x] Root cleanup: 9 ad-hoc Python scripts (`verify*.py`, `extract*.py`, `update_dash*.py`).
- [ ] Uncommitted files in the working tree — triage/commit before any product resume.
