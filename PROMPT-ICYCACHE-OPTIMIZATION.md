# PROMPT: IcyCache — Audit Complet, Delta d'Amélioration & Architecture Cible

## CONTEXTE

Tu es un architecte LLM sénior spécialisé en caching, routing et optimisation d'inférence. Tu vas analyser un système existant appelé **IcyCache** et proposer un delta complet pour le transformer d'un simple cache sémantique en un **gateway intelligent combinant routing + cache + token saver + latency saver**.

## 1. CE QU'EST ICYCACHE

IcyCache est un gateway/proxy LLM open-source (Python, MIT) qui s'intercale entre un client (Hermes Agent) et des providers LLM (OpenAI, Anthropic, Groq, Cerebras, NVIDIA, etc.). Il écoute sur `http://127.0.0.1:8080` et expose une API compatible OpenAI.

### Architecture actuelle (lue du source code)

**Composants:**

| Composant | Port | Fichier | Rôle |
|-----------|------|---------|------|
| Gateway HTTP | 8080 | `src/server.py` (65KB) | Proxy principal, reçoit requêtes OpenAI-compatible, routing par path-prefix |
| MCP Server | 8081 | `src/mcp_server.py` (61KB) | Expose outils cache management (check_tool_loop, clear_cache, get_cache_stats, proxy_tool, etc.) |
| MCP Gateway | 8083 | `src/mcp_gateway.py` (14KB) | Gateway MCP pour tool proxy |
| Prefix Proxy | 8090 | `src/prefix_proxy.py` (16KB) | Proxy séparé pour cache de préfixe côté provider (Anthropic cache_control, OpenAI prompt_cache_key) |
| Core | - | `src/icy_core.py` (15KB) | Config, DB SQLite, WebSocket hub, loop guard |
| Semantic | - | `src/icy_semantic.py` (16KB) | Cache sémantique Qdrant + embeddings |
| Normalize | - | `src/icy_normalize.py` (11KB) | Normalisation des prompts (politesse, synonymes, nombres) |
| Lang | - | `src/icy_lang.py` (7KB) | Extraction d'entités multilingue (ancres soft) |
| Upstream Client | - | `src/upstream_client.py` (4KB) | Client HTTP vers upstreams |

**Routing actuel — par path-prefix:**

```
Client → http://127.0.0.1:8080/<upstream>/v1/chat/completions
                              ^^^^^^^^
                              omniroute, nvidia, groq, cerebras, vertex, etc.

Sans prefix → default_upstream = "omniroute"
Avec header X-IcyCache-Upstream: <name> → override
Avec champ "upstream" dans le body → override
```

**20 upstreams définis** dans `config/icycache.gateway.json`:
omniroute, lmstudio, ollama, openai, anthropic, nvidia, groq, cerebras, openrouter, kilo, nous, copilot, ai-gateway, huggingface, google-aistudio, llm7io, mistral, cloudflare, ollama-cloud, vertex

**Cache exact (SQLite):**
- Clé: `SHA256(prompt_normalisé)` → stocke: normalized_prompt, original_prompt, response, is_stream, provider, model, created_at, last_accessed, access_count
- Normalisation: retire la politesse ("please", "stp", "s'il te plaît"), canonise les synonymes (config→configuration, setup→configuration), normalise les nombres (mots→chiffres)
- TTL: 604800 secondes (7 jours)
- Max entries: 50000
- DB path: `db/cache.db` (SQLite, WAL mode)

**Cache sémantique (Qdrant + embeddings):**
- 2e niveau de cache (consulté APRÈS un miss exact)
- Embedder: `fastembed` in-process (BAAI/bge-small-en-v1.5, 384d) avec fallback HTTP vers LM Studio (`text-embedding-qwen3-embedding-4b`, 2560d)
- Qdrant: mode fichier local (`D:/IcyCache/db/qdrant_local`, zero external server)
- Threshold: 0.75 (hard), 0.82 (relaxed)
- **Ancres anti-faux-positif:**
  - Hard: nombres, quotes, chemins (C:\, ./, /), unités (kg, km, MB, ms, %), URLs
  - Soft: entités multilingues (résolution par moteur `icy_lang.py`)
  - Logique d'acceptation: score ≥ RELAX → accepte même si ancres diffèrent légèrement (sauf conflit hard); score ≥ HARD_MIN → requiert ancres soft partagées OU ancres hard identiques
- **Éligibilité:** rejette les requêtes avec tools, tool_calls, tool_call_id, contenu multimodal, input multi-items
- **Scope:** un hit sémantique ne franchit JAMAIS le scope (upstream + path + kind + model + temperature + top_p + seed + response_format + max_tokens + n + stop + logit_bias + frequency_penalty + presence_penalty + reasoning_effort + logprobs + top_logprobs)
- Indexation asynchrone (thread de fond, ne bloque jamais la réponse)

**Prefix Proxy (port 8090, séparé):**
- Anthropic: injecte `cache_control: {"type": "ephemeral"}` sur les blocs system/tools (pas sur le dernier message user)
- OpenAI-compatible: injecte `prompt_cache_key` = hash(system + 1er message user + model) pour coller les tours au même préfixe cache
- Mesure: tokens lus/écrits dans le cache du provider → GET /api/prefix-stats
- Recyclage de client httpx sur erreur (BUG-001 fix)

**Tool Cache:**
- Cache les résultats d'outils MCP avec TTL par outil
- Downstream tools configurés: github (3600s), fetch (3600s), omniroute (1800s), qwen-chroma (7200s), loom (3600s), etc.
- Loop guard: détecte les boucles d'agent (même tool + mêmes args + mêmes résultats répétés) → warn après 3, block après 5

### Comment IcyCache est plug à Hermes

Hermes est un agent LLM desktop (Python) avec un système de config YAML (`config.yaml`, 3488 lignes).

**Config actuelle:**
```yaml
# Provider principal = IcyCache (tout le trafic LLM passe par ici)
model:
  default:
    provider: icycache  # → http://127.0.0.1:8080/v1 (default_upstream = omniroute)

delegation:
  provider: icycache  # même chose pour la délégation

providers:
  icycache:
    base_url: http://127.0.0.1:8080/v1
    default_model: hermes-free
    discover_models: false
    key_env: HERMES_CUSTOM_OMNIROUTE_API_KEY
    request_timeout_seconds: 120

  cerebras:
    base_url: http://127.0.0.1:8080/cerebras/v1  # ← passe par IcyCache
  nvidia:
    base_url: http://127.0.0.1:8080/nvidia/v1    # ← passe par IcyCache
  groq:
    base_url: http://127.0.0.1:8080/groq/v1      # ← passe par IcyCache
  cloudflare:
    base_url: http://127.0.0.1:8080/cloudflare/v1 # ← passe par IcyCache
  copilot:
    base_url: http://127.0.0.1:8080/copilot/v1   # ← passe par IcyCache
  llm7io:
    base_url: http://127.0.0.1:8080/llm7io/v1    # ← passe par IcyCache
  ollama:
    base_url: http://127.0.0.1:8080/ollama-cloud/v1 # ← passe par IcyCache
  omniroute:
    base_url: http://127.0.0.1:8080/omniroute/v1 # ← passe par IcyCache

  # --- CES PROVIDERS BYPASSENT ICYCACHE ---
  vertex:
    # pas de base_url, utilise Google ADC (Application Default Credentials)
  nous:
    # pas de base_url, provider built-in Hermes
  kilo:
    base_url: https://ai-gateway.kilo.ai/api/v1  # ← DIRECT, bypass
  kilo-custom:
    base_url: https://ai-gateway.kilo.ai/api/v1  # ← DIRECT, bypass
  google-aistudio:
    base_url: https://generativelanguage.googleapis.com/v1beta/openai/ # DIRECT
  huggingface-custom:
    base_url: https://router.huggingface.co/v1  # DIRECT
  openrouter:
    # pas de base_url, provider built-in
  openrouter-custom:
    base_url: https://openrouter.ai/api/v1  # DIRECT
  mistral-custom:
    base_url: https://api.mistral.ai/v1  # DIRECT
  lmstudio:
    base_url: http://localhost:1234/v1  # DIRECT (local)

# 35+ fallback_providers dans la liste — TOUS bypassent IcyCache
# 2 delegation.fallback_providers — bypassent aussi
```

**Problème clé:** Hermes envoie `model.default.provider: icycache` qui pointe vers `http://127.0.0.1:8080/v1` SANS prefix d'upstream → tout le trafic par défaut va vers omniroute seulement. Les 9 autres providers qui passent par IcyCache le font uniquement quand Hermes les sélectionne explicitement (fallback). Les 10 providers directs ne passent jamais par IcyCache.

**MCP IcyCache dans Hermes:** `enabled: false` (désactivé). Les outils IcyCache (get_cache_stats, clear_cache, etc.) ne sont pas accessibles à l'agent.

## 2. CE QUE ICYCACHE EST SUPPOSÉ FAIRE

D'après le README et la documentation:

1. **Cache exact:** Éliminer les appels API redondants pour des prompts identiques (normalisés) → 100% d'économie sur un hit
2. **Cache sémantique:** Servir des réponses pour des prompts sémantiquement similaires (paraphrases, reformulations) → économie + latence ~0
3. **Prefix caching:** Activer le cache de préfixe côté provider (Anthropic cache_control, OpenAI prompt_cache_key) → réduction du coût des tokens d'entrée répétés
4. **Tool cache:** Cacher les résultats d'outils MCP pour éviter les appels répétés → économie de latence
5. **Loop guard:** Détecter et bloquer les boucles d'agent (même tool + mêmes args + mêmes résultats) → économie de tokens
6. **Multi-upstream routing:** Router vers 20 providers via path-prefix → unification des APIs
7. **Normalisation:** Maximiser les hits exacts en normalisant les prompts (politesse, synonymes, nombres)
8. **Observabilité:** Dashboard avec métriques (hits, misses, tokens sauvés, latence) via WebSocket hub

## 3. PROBLÈMES IDENTIFIÉS (VÉRIFIÉS RUNTIME)

### 3.1 Cache: 0% de hit rate
- **47 entries, 0 hits** dans le cache exact → le cache stocke mais ne sert jamais
- Cause probable: la normalisation crée des clés trop spécifiques, ou le trafic est trop varié pour des hits exacts
- Le cache sémantique est configuré mais **conflit de config**: `semantic_cache.json` dit `semantic_enabled: true` mais `icycache.gateway.json` dit `enable_semantic: false` → le cache sémantique est probablement désactivé au runtime

### 3.2 Embedder dimension mismatch
- fastembed utilise `BAAI/bge-small-en-v1.5` (384d)
- LM Studio fallback utilise `text-embedding-qwen3-embedding-4b` (2560d)
- Si les deux sont utilisés en alternance, les vecteurs ont des dimensions incompatibles → Qdrant ne peut pas match → 0 hits sémantiques garantis

### 3.3 Routing: seulement omniroute par défaut
- `default_upstream = "omniroute"` → tout le trafic sans prefix va vers omniroute
- 10 providers sur 19 bypassent IcyCache entièrement
- Pas de routing intelligent (par complexité, coût, latence, disponibilité)

### 3.4 RAM / DB bloat
- DB SQLite: 104.4 MB mais 100.6 MB reclaimable (25,756 pages libres sur 26,724)
- 4,818 events accumulés, jamais de VACUUM
- Processus IcyCache: ~204 MB RAM
- Système: 12.5 GB / 31.4 GB (40% — au-dessus du ceiling 35%)

### 3.5 Prefix Proxy non intégré
- Le Prefix Proxy (port 8090) est un service SÉPARÉ qui n'est pas dans le chemin de requête principal
- Aucun provider Hermes ne pointe vers le port 8090
- Le prefix caching côté provider n'est donc JAMAIS activé

### 3.6 Pas de fallback/retry intelligent
- Si un upstream retourne 429/500, IcyCache ne fallback pas vers un autre provider
- `sticky_upstream: true` → reste sur le même upstream même s'il est dégradé

### 3.7 Pas de classification de complexité
- Aucun mécanisme pour router les requêtes simples vers des modèles moins chers
- Tout va au même modèle/provider

## 4. RECHERCHE — ÉTAT DE L'ART (NOVEMBRE 2026)

### 4.1 Gateways LLM open-source (novembre 2026)

| Gateway | Langage | License | Overhead | Routing | Cache | MCP | Notes |
|---------|---------|---------|----------|---------|-------|-----|-------|
| **Bifrost** | Go | Apache-2.0 | 11µs @ 5k RPS | CEL rules, weighted, fallbacks | Sémantique intégré | Oui | 23+ providers, Complexity Router (SIMPLE/MEDIUM/COMPLEX), acquis partiellement par Palo Alto |
| **LiteLLM** | Python | MIT | 5-25ms | Rules, weighted, least-busy, cost-based, latency-based | Exact + sémantique | MCP gateway | 100+ providers, 63K stars, spend tracking |
| **Portkey** | TypeScript | MIT | - | Routing, fallbacks | Exact + sémantique | MCP registry | 250+ LLMs, guardrails, acquis par Palo Alto |
| **Kong AI Gateway** | Lua/Go | Apache-2.0 | 1-5ms | Plugin-based | Sémantique | Oui | Scale enterprise, NGINX-based |

### 4.2 Recherche académique récente

**Semantic caching:**
- **MVR-cache (ICML 2026):** Multi-Vector Retrieval + segmentation apprise par RL → +37% hit rate vs SOTA, même garantie de correction. Code: github.com/PKU-SDS-lab/MVR-Cache
- **LaCache (arXiv 2608.01718, oct 2026):** Cache sémantique robuste avec draft LLM pour vérification → 1.6x moins de overhead, défense contre les attaques par collision de clé
- **"Closing the Operational Gap in Semantic Caching" (EMNLP 2026 Industry):** Nouvelles métriques P-CHR AUC et ORR → PR-AUC est trompeur pour les caches, le modèle avec le meilleur PR-AUC est souvent le pire en production
- **Continuous Semantic Caching (2026):** Théorie du cache sémantique dans un espace d'embedding continu → ε-net dynamique + kernel ridge regression
- **Semantic Caching (Microsoft, 2025):** Le cache sémantique optimal est NP-hard → Reverse Greedy + bandit learning
- **IceCache (2026):** Clustering sémantique pour pages KV → 99% accuracy à 25% du budget de tokens

**Routing:**
- **RouteLLM (Ong et al., 2024):** Routers entraînés → >50% de réduction de coût sans perte de qualité
- **FrugalGPT:** Cascade → match la qualité du meilleur modèle avec jusqu'à 98% de réduction de coût
- **UniRoute (ICLR 2026):** K-Means routing → même performance que Qwen2.5-72B à 80.2% du coût
- **AgentRouter / SAAR (2026):** 60-75% de réduction sur trajectoires d'agents
- **arXiv 2611.15911 (nov 2026):** Framework formel cost-quality pour routing → réduction d'ordre de grandeur possible avec un router calibré

**KV cache / Prefix caching:**
- **Google GKE Inference Gateway:** Load-aware routing (scrape Prometheus) + content-aware routing (prefix → pod avec KV cache) → 35% faster TTFT, 2x better P95, doubled prefix cache hit rate (35%→70%)
- **LMCache:** KV cache across GPU/CPU/disk/network → 3-10x TTFT improvement
- **"Can I Buy Your KV Cache?" (2026):** Marketplace de KV cache → 9-50x cheaper compute

**Prompt compression:**
- **LLMLingua-2:** 2-5x typical compression on retrieved context
- **Tool-output compression:** 20-35% of coding-agent input (caveman 33.2%, sqz 24.7%, Headroom ~20%)
- **Tool search + programmatic tool calling:** >85% off ~55K-token tool-schema prefix

### 4.3 Synthèse des leviers d'optimisation (novembre 2026)

| Levier | Ce qu'il réduit | Économie reportée | Quand ça marche |
|--------|----------------|-------------------|-----------------|
| Cache sémantique | Appels qui n'ont pas besoin d'atteindre le modèle | 20-95% du trafic cacheable | Questions répétées avec réponses user-independent |
| Cache exact | 100% du coût sur répétitions exactes | 100% sur les hits | Prompts identiques (après normalisation) |
| Prefix caching | Prix d'entrée des préfixes répétés | 90-97.5% off (Anthropic 0.1x read) | Long préfixe statique réutilisé dans la même session |
| Model routing | Prix par token sur requêtes simples | 50-80% du trafic routé | Trafic mixte facile/difficile classifiable |
| Cascade | Escalade vers modèle plus gros si confiance basse | Jusqu'à 98% (FrugalGPT) | Tâches avec self-assessed confidence |
| Prompt compression | Tokens par requête (input) | 2-5x sur RAG context | Context retrieved volumineux |
| Tool-output compression | Input des coding agents | 20-35% | Tool schemas volumineux |
| Batch API | Prix par token | 50% off | Travail non urgent |
| Quantization | GPU memory / hardware per token | - | Self-hosted |

### 4.4 Discussion communautaire (Reddit, novembre 2026)

- r/mlops: "Portkey routing is most robust but docs deteriorate after setup; Bifrost is a good starting point"
- r/LocalLLaMA: KV cache reuse across endpoints is the killer feature; semantic cache on a gateway is debated (adds complexity vs just L4/L7 routing)
- r/LLMDevs: 40% savings from routing alone (switching to cheaper models); semantic caching prevents infinite agent loops
- r/developersIndia: Go gateway with <5µs overhead, 250x faster than LiteLLM, 2-layer caching (exact L1 Redis + semantic L2 Qdrant), PII redaction, cost forecasting — 21K RPS
- Consensus: **routing first** (reduce number of large-model calls), **then caching** (cut cost of remaining), **then quantization** (shrink time per call)

## 5. CE QUE JE VEUX

### 5.1 Objectif
Transformer IcyCache d'un simple "cache sémantique qui ne marche pas" en un **gateway LLM intelligent** qui combine:

1. **Routing intelligent** — pas juste path-prefix statique, mais routing par:
   - Complexité de la requête (simple → modèle cheap, complexe → modèle frontier)
   - Coût par token (diriger vers le provider le moins cher pour le modèle demandé)
   - Latence (provider le plus rapide pour le modèle demandé)
   - Disponibilité/santé (fallback automatique si provider down)
   - Cache-awareness (router vers le provider qui a déjà le préfixe en cache)

2. **Cache multi-niveau efficace** — pas 0% de hit rate:
   - L1: Cache exact (hash normalisé) — le plus rapide, 100% d'économie
   - L2: Cache sémantique (embeddings + Qdrant) — pour les paraphrases
   - L3: Prefix caching côté provider (Anthropic cache_control, OpenAI prompt_cache_key) — déjà codé mais pas intégré
   - Fix du 0% hit rate: diagnostiquer pourquoi le cache ne sert jamais, corriger la normalisation, aligner les dimensions d'embedding

3. **Token saver** — au-delà du cache:
   - Prompt compression (réduire les tokens d'entrée)
   - Tool-output compression (réduire le bruit des résultats d'outils)
   - Context trimming (envoyer seulement le contexte pertinent)
   - Coalescing des requêtes en vol identiques (in-flight dedup)

4. **Latency saver** — au-delà du routing:
   - Prefetching prédictif (précharger les réponses probables)
   - Streaming optimisé (zero-copy, pas de buffering intermédiaire)
   - Connection pooling persistant par upstream
   - Health checking proactif (ne pas attendre un timeout pour savoir qu'un provider est down)

### 5.2 Delta complet demandé

Je veux un **delta complet** = la différence entre ce qui existe et ce qui devrait exister, incluant:

1. **Diagnostic précis** du 0% hit rate (cause racine, pas de devinette)
2. **Architecture cible** (diagramme, flux de requête, composants)
3. **Plan d'implémentation** par ordre de priorité (impact/effort)
4. **Config cible** pour `icycache.gateway.json` (quels champs changer/ajouter)
5. **Config cible** pour Hermes `config.yaml` (comment pluguer TOUS les providers par IcyCache)
6. **Code changes** nécessaires (quels fichiers, quelles fonctions, quels algorithmes)
7. **Métriques** à implémenter pour mesurer l'efficacité (hit rate, tokens saved, latency saved, $ saved)
8. **Risques** et mitigations (false positives du cache sémantique, auth cassée pour vertex/nous, etc.)
9. **Benchmarking plan** — comment prouver que ça marche (3 tailles: 200/5000/20000 tokens)

### 5.3 Contraintes

- **Budget 0$** — tout doit être gratuit/open-source, pas de service payant
- **CPU-only** — pas de GPU, pas de VRAM (machine: i7-1185G7, 32GB RAM, Iris Xe)
- **Windows** — PowerShell 7, Python 3.12, pas de Docker
- **Python** — IcyCache est en Python (FastAPI + httpx), doit le rester
- **Pas de réécriture complète** — patchs delta sur le code existant, pas un from-scratch
- **Local-first** — embeddings locaux (fastembed ou LM Studio), Qdrant local, pas de service externe
- **Free providers only** — omniroute (free), vertex (free tier), groq (free), cerebras (free), nvidia (free), kilo (free), cloudflare (free), etc.
- **RAM ceiling 35%** — IcyCache doit rester léger (actuellement ~204MB, cible <150MB)

## 6. QUESTIONS SPÉCIFIQUES

1. **Pourquoi 0% de hit rate?** Le cache stocke 47 entries mais ne sert jamais. Hypothèses: (a) la normalisation change la clé entre le write et le read, (b) le trafic est trop varié, (c) le cache sémantique est désactivé par le conflit de config, (d) l'embedder 384d vs 2560d casse Qdrant. Quelle est la cause la plus probable et comment le diagnostiquer?

2. **Comment implémenter le routing par complexité** sans ajouter un LLM classifieur (trop coûteux)? Quels signaux peu coûteux (token count, prompt structure, presence de code, longueur) peuvent servir de proxy pour la complexité?

3. **Comment intégrer le Prefix Proxy** (port 8090) dans le chemin principal (port 8080) sans dupliquer le code? Faut-il le merge dans server.py ou le garder séparé et l'appeler en interne?

4. **Comment router TOUS les providers par IcyCache**, y compris vertex (Google ADC) et nous (built-in Hermes)? Faut-il que IcyCache gère l'auth de chaque provider, ou peut-il forwarder les headers d'auth du client?

5. **Quelles métriques prioriser** pour prouver que IcyCache apporte une valeur réelle? Hit rate, tokens saved, latency saved, $ saved — lesquels sont mesurables sans estimation?

6. **Comment réduire la RAM** de 204MB à <150MB? Le Qdrant local embedded consomme combien? fastembed in-process consomme combien? Peut-on utiliser un embedder plus léger?

7. **Faut-il abandonner IcyCache pour LiteLLM/Bifrost** ou l'améliorer? IcyCache a déjà 20 upstreams, tool cache, loop guard, prefix proxy — LiteLLM/Bifrost n'ont pas ces features custom. Mais ils ont le routing intelligent et le cache qui marche. Trade-off?

8. **Comment implémenter le coalescing des requêtes en vol** (in-flight dedup)? Si deux requêtes identiques arrivent en même temps, ne faire qu'un seul appel upstream et servir les deux clients avec la même réponse.

9. **Quels patterns de fallback** implémenter? 429 → retry avec backoff sur même provider, puis fallback vers autre provider avec le même modèle? 500 → fallback immédiat? Timeout → circuit breaker?

10. **Comment implémenter le cache-aware routing** (router vers le provider qui a déjà le préfixe en cache) sans accès aux metrics internes des providers? Peut-on le faire avec un cache local de "quel provider a déjà vu ce préfixe"?

## 7. FORMAT DE RÉPONSE ATTENDU

Structure ta réponse ainsi:

### A. Diagnostic (cause racine du 0% hit rate)
Analyse précise, basée sur le code source fourni, de pourquoi le cache ne fonctionne pas.

### B. Architecture cible
Diagramme textuel du flux de requête optimisé, avec tous les composants et leurs interactions.

### C. Delta d'implémentation
Tableau: | Fichier | Fonction | Changement | Priorité | Impact | Effort |

### D. Config cible
JSON/YAML complet pour `icycache.gateway.json` et les changements Hermes `config.yaml`.

### E. Code changes
Pseudocode ou diff pour chaque changement critique (pas de code complet, juste la logique).

### F. Métriques & benchmarking
Quoi mesurer, comment, avec quelles formules.

### G. Risques & mitigations
Tableau: | Risque | Probabilité | Impact | Mitigation |

### H. Recommandation finale
Garder IcyCache + améliorer, ou migrer vers LiteLLM/Bifrost + adapter? Justifier avec des chiffres.
