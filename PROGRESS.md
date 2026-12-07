# IcyCache — PROGRESS Report

## 2026-12-06 — v0.7.0 Source Audit, 5 Core Fixes & Streaming Dedup

**Summary.** Source-code audit identified and resolved 5 runtime-verified defects across configuration consistency, latency-aware routing, SQLite event retention, and in-flight streaming deduplication, plus 3 pre-existing deduplication bugs uncovered during verification.

**Changed.**
1. **Removed contradictory semantic config (`config/icycache.gateway.json`)**: stripped conflicting `enable_semantic` and `semantic_threshold` keys from both `cache` and root sections; `config/semantic_cache.json` is now documented as the single source of truth.
2. **Unified semantic config resolution (`src/icy_semantic.py`, `src/server.py`, `src/mcp_server.py`, `tests/test_cache_eligibility.py`)**: centralized resolution in `icy_semantic.resolve_semantic_cfg(gateway_cache, config_file)` (`env > semantic_cache.json > gateway fallback`, key-by-key). Eliminated divergent defaults between HTTP gateway and MCP server (`relax=0.82`, local Qdrant path `D:/IcyCache/db/qdrant_local`).
3. **Activated router latency weight (`src/server.py`, `src/icy_fallback.py`)**: measured real request latency via `time.perf_counter()` and passed `latency_ms` to `_HEALTH.record_success(...)` on JSON, streaming, and fallback paths so `latency: 0.30` actively ranks upstreams.
4. **Events retention & SSE tick optimization (`src/icy_core.py`, `src/server.py`)**: added `EVENTS_RETENTION_DAYS = 30`, `EVENTS_MAX_ROWS = 500_000`, write-path janitor, in-memory counter, 7-day `agent_events` purge, `vacuum_db()`, and `POST /api/events-purge` (`X-IcyCache-Confirm: FORCE_DELETE`). Removed `COUNT(*)` from the `/api/live` 0.7 s SSE tick (now `MAX(id)` only).
5. **Wired streaming deduplication (`src/icy_dedup.py`, `src/server.py`, `tests/test_dedup_stream.py`)**: connected `coalesce_stream()` and `record_dedup()` with a per-key shared `asyncio.Event` set inside `forward_stream`'s generator after `CACHE.set`. Fixed 3 pre-existing bugs: coroutine-vs-factory crash on concurrent callers, premature stream-done signaling before cache write, and unbounded `_buffered()` memory buffering.

**Verified (measured runtime output).**
- `venv\Scripts\python.exe -m pytest tests -q`: **133 passed, 0 failed, 0 warnings** (includes new permanent `tests/test_dedup_stream.py`).
- Runtime semantic config: `enabled=True threshold=0.75 relax=0.82 qdrant=D:/IcyCache/db/qdrant_local`.
- Latency routing: `avg_latency_ms=250.0` → `latency_score=0.95` (previously constant `0.5`).
- Retention constants: `EVENTS_RETENTION_DAYS=30`, `EVENTS_MAX_ROWS=500000`.
- Streaming dedup: 5 concurrent identical SSE requests → **1** upstream call, hit-types `['live-stream', 'dedup-replay' × 4]`, identical bodies, `dedup_total=4, inflight=0`.
- JSON dedup: 5 concurrent identical requests → **1** upstream call, shared result, `dedup_total=4, inflight=0`.

---

## 2026-11-29 — CCR store + recovery tool (context-compression retrieve)

**Asked.** Add a Compress-Cache-Retrieve (CCR) store to IcyCache: when a tool output is
large, store it compressed and return a pointer/hash instead of the full text; provide a
`recover` tool that reloads the original content on demand by id/hash.

**Changed.**
- `src/icy_cache_store.py`: CCR path added to the cache store — `_ccr_compress` /
  `_ccr_decompress` (zlib), a `_CCR_COMPRESS_THRESHOLD` gate (8192 bytes) so small payloads
  pass through untouched, and `ccr_recover(id_or_hash)` to retrieve the original content.
  Stored compressed under a dedicated key space, disjoint from the exact/contextual cache.

**Verified (real runtime output).**
- Compress→decompress roundtrip: `20000 -> 44 bytes`, content identical (`ITEM2_CCR_OK`).
- `ccr_recover` returns the original payload by id.

---

## Version Bump
- **0.4.1 → 0.5.0** — DELTA-005 : cache contextuel (L2) + politique de prefix cache par upstream

## Diagnostic (mesuré sur `db/cache.db`, 5 088 événements du 22→24 nov 2026)

| Mesure | Valeur |
|---|---|
| HIT / MISS / BYPASS | 463 / 4 568 / 57 → **hit rate réel 9,1 %** |
| Plafond exact atteint | **8,9 %** (4 637 clés distinctes / 5 088 requêtes) |
| Entrées de cache / questions uniques | 256 / **89** (65 % de doublons) |
| Exemple mesuré | « review the conversation above and update the skill library » → 100 requêtes, **100 clés** |
| Hits sémantiques | 6 / 5 088 |
| Payload table `cache` | 33,2 Mo pour 256 entrées (130 Ko/entrée) |

**Conclusion** : le cache exact est déjà à son plafond (9,1 % ≈ 8,9 %). La clé hash le
corps complet (système + tools + **tout l'historique** + `tool_call_id`) : sur un client
agentique elle change à chaque tour. Sans changement de clé, le hit rate ne peut pas monter.

## Changements (vague 1 + 2)

### Cache contextuel — L2 (le levier de hit rate)
- `src/icy_normalize.py` : `cache_key_contextual()`, `context_digest()`, `system_digest()`,
  `tools_digest()`, `strip_volatile()`. Clé = (champs de génération) + (système) + (tools) +
  (trace des outils + fenêtre de contexte K) + (question normalisée). Préfixe `ctx:` →
  espace disjoint de l'espace exact. `GEN_FIELDS` devient la source unique des champs de
  génération (importée par `icy_semantic.py`).
- `src/icy_cache_store.py` : colonne additive `key_type`, création de table si absente
  (le store est autonome), signature `set(..., key_type=...)`.
- `src/server.py` : lookup contextuel après le miss exact, duplication de la réponse sous la
  clé contextuelle, **refus** de dupliquer une réponse portant des `tool_calls`
  (non rejouable).
- `src/icy_core.py` + `server.py` : colonne `events.ctx_hash` → instrument de mesure du
  plafond contextuel sur le trafic réel.

### Prefix cache — le vrai cache, par upstream
- `src/upstream_utils.py` : `resolve_prefix_mode()` (précedence per-upstream > table
  globale > défaut > env), `mutate(..., mode=...)`, `_prefix_digest()` (système + tools +
  1er message user + modèle).
- **Correction Anthropic** : `_inject_anthropic_cache_control()` ne pose plus un
  `cache_control` sur **chaque** tool (Hermes en envoie des dizaines) → 1 breakpoint sur le
  dernier tool + 1 sur le système, dans la limite des **4 breakpoints** de l'API Anthropic.
- **Correction du digest** : le `prompt_cache_key` est calculé sur le corps **final**
  (après token savers), donc sur les tools réellement compressés.
- `config/icycache.gateway.json` : section `prefix_cache` (`default_mode`, `modes`,
  `history_breakpoint`) + section `cache.contextual` (`enabled`, `ctx_window`).

### Cache sémantique
- `src/server.py` : `semantic_query()` n'embarque **plus le system prompt** dans le vecteur
  (il dominait le cosinus et rendait le seuil 0,75 non discriminant) → seule la question
  est vectorisée, le système devient un filtre (empreinte dans le scope).
- `src/icy_semantic.py` : scope inchangé côté upstream (invariant de sécurité : un alias de
  modèle peut résoudre vers des modèles réels différents) + empreinte système ajoutée ;
  indexation via **pool borné** (2 workers + 32 places) au lieu d'un thread par requête
  (4 568 threads pour 5 088 requêtes mesurées).

### Observabilité
- Réponses HIT : headers `X-IcyCache-Hit-Type` (`exact` / `normalized` / `contextual` /
  `semantic`) et `X-IcyCache-Saved-Tokens`.

## Outils ajoutés
| Fichier | Rôle |
|---|---|
| `tools/measure_hit_rate.py` | hit rate réel + plafond exact + plafond contextuel |
| `tools/probe_prefix_cache.py` | sonde du support `prompt_cache_key` par upstream (**appels externes : à lancer par l'utilisateur**) |
| `tools/e2e_contextual_cache.py` | E2E local : faux upstream + vraie gateway, 7 contrôles |
| `tests/test_contextual_cache.py` | 15 tests : stabilité, périmètre, garde-fous |
| `tests/test_prefix_cache_policy.py` | 16 tests : précédence, plafond 4 breakpoints, digest |

## Preuves d'exécution (historique v0.5.0)
- `pytest` (à l'époque v0.5.0) : 105 passés / 10 échecs pré-existants — **résolu depuis v0.7.0 : 133 passés, 0 échec, 0 warning**.
- `tools/e2e_contextual_cache.py` : **PASS 7/7** — miss, hit exact, hit contextuel sur
  historique différent, **rejeu refusé** si le résultat d'outil a changé.
- `tools/measure_hit_rate.py` : hit rate réel 9,1 %, plafond exact 8,9 %.

## Remaining Backlog (post-v0.7.0)
1. `zlib` compression on the `cache.response` column + stop storing the prompt twice (`33 MB → ~6 MB`).
2. `CacheStore`: move the global lock out of `src/icy_cache_store.py` and take TTL `DELETE` + `COUNT(*)` off the cache write path. *(Resolved in v0.7.0 for `events`: 30-day retention, 500k cap, janitor, `VACUUM`, and SSE `MAX(id)` tick.)*
3. *(Resolved in v0.7.0 for semantic settings)* Semantic config unified across gateway + MCP via `icy_semantic.resolve_semantic_cfg()` and `config/semantic_cache.json`; `icycache.json` `max_entries` alignment remains optional.
4. Tool cache: expand read allowlist for agentic traffic.
5. Dashboard per-hit-type metrics visualization.
6. *(Done)* Root ad-hoc script cleanup tracked separately in `TODO.md`.
