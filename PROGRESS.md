# IcyCache — PROGRESS Report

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

## Preuves d'exécution
- `pytest` : **105 passés / 10 échecs** (baseline avant travaux : 74 passés / **10 échecs
  identiques**) → **+31 tests, 0 régression**. Les 10 échecs sont pré-existants
  (ancres de grounding sémantique, ripples du dashboard) et hors périmètre.
- `tools/e2e_contextual_cache.py` : **PASS 7/7** — miss, hit exact, hit contextuel sur
  historique différent, **rejeu refusé** si le résultat d'outil a changé.
- `tools/measure_hit_rate.py` : hit rate réel 9,1 %, plafond exact 8,9 %.

## Reste à faire (vague 3, non traité)
1. `zlib` sur la colonne `response` + ne plus stocker le prompt 2× → 33 Mo → ~6 Mo.
2. Sortir le `DELETE` TTL + `COUNT(*)` de chaque écriture (janitor périodique) ; sortir le
   lock global de `CacheStore` ; rétention + `VACUUM` sur `events`.
3. Unifier les 3 configs (`icycache.json` / `icycache.gateway.json` / `semantic_cache.json` :
   `max_entries` 200 000 vs 50 000, `enable_semantic` true/false/true, seuils 0,80/0,95/0,75).
4. Tool cache : 2 entrées / 1 hit mesuré — le cache d'outils est le vrai levier du trafic
   agentique, à étendre (allowlist de lecture).
5. `PROGRESS.md` et le dashboard ne sont pas à jour des métriques par type de hit.
6. Nettoyage racine : 9 scripts Python ad hoc (`verify*.py`, `extract*.py`, `update_dash*.py`).
