"""Cache sémantique hybride — DELTA-002 Volet B.

Qdrant est importé LAZILY: si qdrant-client n'est pas installé ou Qdrant est down,
tout échec = miss silencieux → upstream. Jamais de panne.

Embedding model: auto-discovery via /v1/models (pas de hardcodage).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

# Source UNIQUE de la normalisation des nombres (mots-nombres -> chiffres,
# operateurs verbaux -> symboles). Importee aussi par icy_normalize, qui calcule
# la cle de cache EXACT : les deux copies divergeaient et les deux cassaient
# le francais ("plus de details" -> "plus+de details").
from icy_normalize import normalize_numbers  # noqa: F401
from icy_normalize import GEN_FIELDS as _SCOPE_FIELDS  # noqa: F401  (source UNIQUE)
from icy_normalize import system_digest  # noqa: F401
from icy_lang import extract_soft  # noqa: F401

logger = logging.getLogger("icycache.semantic")

# Fichier de config principal (pour localiser semantic_cache.json a cote).
# La config gateway est injectee par l'appelant via resolve_semantic_cfg().
_CONFIG_FILE = os.environ.get("ICYCACHE_CONFIG") or "config/icycache.gateway.json"

# --- Pool d'indexation (borne) ----------------------------------------------
# Avant : UN THREAD par reponse (4 568 threads pour 5 088 requetes mesurees).
# L'indexation est une tache de fond : elle ne doit jamais faire pousser la RAM.
# Pool fixe de 2 workers + semaphore de 32 places : au-dela, on saute
# l'indexation (miss silencieux, jamais d'echec de requete).
_INDEX_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="icy-sem")
_INDEX_SLOTS = threading.Semaphore(32)


def submit_index(fn) -> bool:
    """Planifie une tache d'indexation en arriere-plan. False si le pool est plein."""
    if not _INDEX_SLOTS.acquire(blocking=False):
        return False

    def _wrapped():
        try:
            fn()
        finally:
            _INDEX_SLOTS.release()

    try:
        _INDEX_POOL.submit(_wrapped)
        return True
    except RuntimeError:
        _INDEX_SLOTS.release()
        return False

# ---- Ancres (grounding anti-faux-positif) -----------------------------------

_HARD = [
    ("num", r"\b\d+(?:[.,]\d+)?\b"),
    ("quote", r"[\"'`]([^\"'`]{1,60})[\"'`]"),
    # Un chemin = racine windows ("C:\dir\f"), relatif ("./dir") ou absolu POSIX
    # avec AU MOINS 2 segments. L'ancien motif "(?:\./|/)[^\s]+" matchait TOUT
    # slash : "A/B" -> "/b", "12/24" -> "/24", "cache DNS/web" -> "/web".
    # Consequence : deux paraphrases francaises avaient des ancres hard
    # differentes => le cache semantique ne pouvait jamais repondre.
    ("path", r"\b[A-Za-z]:\\[^\s]+|(?:\./[^\s]+)|(?:/(?:[\w.\-]+/)+[\w.\-]+)"),
    ("unit", r"\b\d+\s?(?:kg|km|cm|mm|mb|gb|tb|ms|min|h|%|°c|°f|usd|eur)\b"),
    ("url", r"https?://[^\s]+"),
]


def extract_hard(text: str) -> frozenset[str]:
    low = text.lower()
    out = set()
    for _, pat in _HARD:
        out.update(m.group(0).strip() for m in re.finditer(pat, low))
    return frozenset(out)


# Ancres SOFT = entites fortes, resolues par le moteur MULTILINGUE
# (src/icy_lang.py) : la casse n'est un marqueur d'entite que dans certaines
# langues. Aucune langue n'est codee en dur ici (cf. extract_soft ci-dessus).


def accepts(query_norm: str, cand: dict, score: float,
            HARD_MIN: float = 0.75, RELAX: float = 0.82, query_soft=None) -> bool:
    if score < HARD_MIN:
        return False
    qh, ch = extract_hard(query_norm), frozenset(cand.get("anchors_hard", []))
    qs = frozenset(query_soft) if query_soft is not None else extract_soft(query_norm)
    cs = frozenset(cand.get("anchors_soft", []))

    # HIGH similarity (>=RELAX): accept only if anchors don't CONFLICT.
    # Hard anchors: reject if they differ at all (exact match required).
    # Soft anchors: reject if candidate has soft anchors that are NOT in query's soft anchors.
    if score >= RELAX:
        if ch != qh:
            return False  # hard anchors differ — different question
        if cs and not cs.issubset(qs):
            return False  # candidate has entities not in query — different entity
        return True

    # MEDIUM similarity (>=HARD_MIN): require shared context.
    # Hard anchors must match exactly. Soft anchors: candidate must be subset of query.
    if ch != qh:
        return False  # hard anchors differ
    if cs and not cs.issubset(qs):
        return False  # candidate entities not in query
    return True


# ---- Embedder (auto-discovery LM Studio) ------------------------------------

class Embedder:
    """Embedding provider with dimension consistency guarantee.

    When base_url is configured (HTTP mode): uses HTTP ONLY — no fastembed.
    This prevents dimension mismatch (384d fastembed vs 2560d HTTP) in Qdrant.
    When no base_url: uses fastembed in-process (zero external server, ~80MB RAM).
    """
    _fe_model = None
    _fe_lock = threading.Lock()

    def __init__(self, base_url: str = "", model: str | None = None, timeout: float = 10.0):
        self._base_url = base_url
        self._model_name = model
        self._http_client = None  # HTTP embedder (used when base_url set)
        self._http_failed = False  # Track HTTP failures for miss silencieux

    @classmethod
    def _get_fe(cls):
        with cls._fe_lock:
            if cls._fe_model is None:
                from fastembed import TextEmbedding
                cls._fe_model = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
                logger.info("fastembed loaded: BAAI/bge-small-en-v1.5 (384d, in-process)")
        return cls._fe_model

    def embed(self, text: str) -> list[float]:
        # HTTP mode (LM Studio): use exclusively — no fastembed fallback
        if self._base_url:
            return self._http_embed(text)
        # Local mode (no URL): use fastembed only
        m = self._get_fe()
        return list(next(m.embed([text])))

    def _http_embed(self, text: str) -> list[float]:
        if self._http_client is None:
            import httpx
            self._http_client = httpx.Client(base_url=self._base_url or "http://127.0.0.1:1234", timeout=10.0)
        r = self._http_client.post("/v1/embeddings", json={"model": self._model_name or "", "input": text})
        r.raise_for_status()
        v = r.json()["data"][0]["embedding"]
        n = sum(x * x for x in v) ** 0.5 or 1.0
        return [x / n for x in v]


# ---- Store Qdrant (lazy import) ---------------------------------------------

class SemanticStore:
    COLL = "icycache_semantic"
    _qdrant = None
    _client = None

    def __init__(self, url: str):
        self._url = url
        self._lock = threading.Lock()
        self._init_qdrant()

    def _init_qdrant(self):
        try:
            from qdrant_client import QdrantClient, models
            SemanticStore._qdrant = (QdrantClient, models)
            # Local file mode (no external server needed)
            if self._url and self._url.startswith("http"):
                logger.info("Qdrant HTTP mode: %s", self._url)
                self._client = QdrantClient(url=self._url)
            else:
                # Local file mode — zero external service
                local_path = self._url or "D:/IcyCache/db/qdrant_local"
                logger.info("Qdrant local file mode: %s", local_path)
                self._client = QdrantClient(path=local_path, force_disable_check_same_thread=True)
        except ImportError:
            logger.info("qdrant-client not installed — semantic cache disabled (miss silencieux)")
            self._client = None
        except Exception as e:
            logger.warning("Qdrant init failed: %s — semantic cache disabled", e)
            self._client = None

    @property
    def available(self) -> bool:
        return self._client is not None

    def ensure(self, dim: int):
        if not self._client:
            return
        try:
            QdrantClient, models = SemanticStore._qdrant
            if not self._client.collection_exists(self.COLL):
                self._client.create_collection(
                    self.COLL,
                    vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE),
                )
        except Exception as e:
            logger.warning("Qdrant ensure collection failed: %s", e)
            self._client = None

    def search(self, sig: str, vec: list[float], seuil: float, top: int = 1):
        if not self._client:
            return None
        try:
            QdrantClient, models = SemanticStore._qdrant
            res = self._client.query_points(
                collection_name=self.COLL, query=vec, limit=top,
                score_threshold=seuil,
                query_filter=models.Filter(must=[models.FieldCondition(
                    key="sig", match=models.MatchValue(value=sig))]),
                with_payload=True,
            ).points
            return res[0] if res else None
        except Exception as e:
            logger.warning("Qdrant search failed: %s — miss silencieux", e)
            return None

    def upsert(self, vec: list[float], payload: dict):
        if not self._client:
            return
        try:
            QdrantClient, models = SemanticStore._qdrant
            with self._lock:
                self._client.upsert(self.COLL, points=[models.PointStruct(
                    id=str(uuid.uuid4()), vector=vec, payload=payload)])
        except Exception as e:
            logger.warning("Qdrant upsert failed: %s — index skipped", e)


# ---- Indexation async (ne bloque jamais) ------------------------------------

def index_async(store: SemanticStore, embedder: Embedder, sig: str,
                 query_norm: str, resp_json: str, query_raw: str | None = None):
    """Indexation en arriere-plan (DELTA-002, cote MCP).

    `query_raw` (texte BRUT) alimente les ancres soft, comme pour la voie
    DELTA-003 : le texte normalise est en minuscules et ne porte donc aucune
    ancre soft. Sans cette coherence, un hit semantique du MCP ne pouvait pas
    etre compare a une entite forte (le garde-fou "Montreal != Quebec City"
    etait inerte sur cette voie).
    """
    def _job():
        try:
            v = embedder.embed(query_norm)
            store.ensure(len(v))
            store.upsert(v, {
                "sig": sig,
                "response": resp_json,
                "anchors_hard": sorted(extract_hard(query_norm)),
                "anchors_soft": sorted(extract_soft(query_raw if query_raw is not None else query_norm)),
                "ts": time.time(),
            })
        except Exception:
            pass  # index échoue → pas grave
    submit_index(_job)

# =============================================================================
# DELTA-003 : cache semantique comme SECOND NIVEAU (gateway HTTP)
# -----------------------------------------------------------------------------
# Regles :
#  - le cache EXACT reste le 1er lookup ; le semantique n'est consulte qu'APRES
#    un miss exact ;
#  - un hit semantique ne franchit JAMAIS le scope (upstream, endpoint, modele,
#    parametres de generation) ;
#  - toute requete potentiellement non rejouable (tools, tool_choice,
#    tool_calls / tool_call_id dans l'historique, contenu multimodal) est BYPASSEE ;
#  - embedder/Qdrant indisponible = miss SILENCIEUX, jamais d'echec de requete.
# =============================================================================
import hashlib  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from typing import Any, Dict, Optional, Tuple  # noqa: E402
from pathlib import Path  # noqa: E402

# Champs de generation qui changent la reponse : ils font partie du scope.
# Source UNIQUE : icy_normalize.GEN_FIELDS (importe ci-dessus).


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def semantic_scope(body: Dict[str, Any], upstream: str, path: str, kind: str = "openai") -> str:
    """Signature de perimetre. Un hit semantique ne franchit JAMAIS ce scope.

    DELTA-005 : le system prompt s'ajoute au scope (filtre d'equivalence du
    cadre applicatif), et le vecteur d'embedding ne contient plus que la
    question (cf. server.semantic_query) : le system prompt, constant et
    volumineux, dominait le cosinus et rendait le seuil non discriminant.

    L'upstream RESTE dans le scope : un alias de modele (ex. "hermes-free")
    peut resoudre vers des modeles reels differents selon le provider. Un hit
    semantique qui traverserait l'upstream pourrait donc rejouer la reponse
    d'un autre modele. C'est le cache CONTEXTUEL (L2, server.build_contextual_key)
    qui joue le role transversal, protege par la trace des outils.
    """
    scope = {"upstream": upstream, "path": path, "kind": kind, "sys": system_digest(body)}
    for f in _SCOPE_FIELDS:
        if isinstance(body, dict) and f in body:
            scope[f] = body[f]
    return hashlib.sha256(_canonical(scope).encode("utf-8")).hexdigest()[:32]


def semantic_eligibility(body: Dict[str, Any]) -> Tuple[bool, str]:
    """(eligible, raison). Refus EXPLICITE, jamais de bypass muet.

    Les tools dans le body = outils DISPONIBLES. Mais la presence de tools
    rend la reponse potentiellement non rejouable (le modele peut les appeler).
    On refuse donc les requetes avec tools. On refuse aussi tool_choice
    (force l'appel) et les historiques contenant des tool_calls/tool_call_id.
    """
    if not isinstance(body, dict):
        return False, "body invalide"
    if body.get("tools"):
        return False, "tools presents : reponse potentiellement non rejouable"
    if body.get("tool_choice") is not None:
        return False, "tool_choice force : reponse d'outil non rejouable"
    for m in body.get("messages") or []:
        if not isinstance(m, dict):
            continue
        if m.get("tool_calls"):
            return False, "historique avec tool_calls : lie a un etat de conversation"
        if m.get("tool_call_id"):
            return False, "historique avec tool_call_id : correlation non rejouable"
        content = m.get("content")
        if isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") not in (None, "text"):
                    return False, "contenu multimodal : non rejouable"
    if isinstance(body.get("input"), list):
        return False, "input multi-items : non rejouable"
    return True, "eligible"


class SemanticLookup:
    """2e niveau de cache. store/embedder injectables (tests sans reseau)."""

    def __init__(self, cfg: Dict[str, Any], store=None, embedder=None):
        self.cfg = dict(cfg or {})
        self.threshold = float(self.cfg.get("semantic_threshold", 0.75))
        self.relax = float(self.cfg.get("semantic_relax_threshold", 0.82))
        self._store = store
        self._embedder = embedder
        self._embedder_failed = False

    @property
    def embedder(self):
        """Auto-discovery LM Studio : LAZY (ne doit jamais casser l'import)."""
        if self._embedder is None and not self._embedder_failed:
            try:
                self._embedder = Embedder(
                    self.cfg.get("semantic_embed_url", "http://127.0.0.1:1234"),
                    model=self.cfg.get("semantic_embed_model"))
            except Exception as e:
                self._embedder_failed = True
                logger.warning("Embedder indisponible (%s) - cache semantique desactive", e)
        return self._embedder

    @property
    def available(self) -> bool:
        if self._store is None or not getattr(self._store, "available", True):
            return False
        return self.embedder is not None

    def lookup(self, query_norm: str, query_raw: str, scope_sig: str):
        """-> (payload, score) ou None. Jamais d'exception (miss silencieux)."""
        if not self.available:
            return None
        try:
            vec = self.embedder.embed(query_norm)
            cand = self._store.search(scope_sig, vec, self.threshold)
            if not cand:
                return None
            score = float(getattr(cand, "score", 0.0))
            payload = getattr(cand, "payload", None) or {}
            if not accepts(query_norm, payload, score, self.threshold, self.relax,
                           query_soft=extract_soft(query_raw)):
                return None
            return payload, score
        except Exception as e:
            logger.warning("Semantic lookup failed (miss silencieux): %s", e)
            return None

    def index(self, query_norm: str, query_raw: str, scope_sig: str, response_json: str) -> None:
        """Indexation en tache de fond : ne bloque jamais la reponse."""
        if not self.available:
            return

        def _job():
            try:
                vec = self.embedder.embed(query_norm)
                self._store.ensure(len(vec))
                self._store.upsert(vec, {
                    "sig": scope_sig,
                    "response": response_json,
                    "model": None,
                    "anchors_hard": sorted(extract_hard(query_norm)),
                    "anchors_soft": sorted(extract_soft(query_raw)),
                    "ts": time.time(),
                    "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                })
            except Exception:
                pass  # indexation echouee -> sans grave

        submit_index(_job)


# =============================================================================
# RESOLUTION DE CONFIG (source UNIQUE)
# =============================================================================
# La resolution du cache semantique etait dupliquee entre src/server.py
# (gateway HTTP) et src/mcp_server.py (serveur MCP) avec des DEFAUTS
# DIFFERENTS (0.95/0.97 côté MCP vs 0.75/0.82 côté gateway) et un fallback
# qdrant_url different (http://127.0.0.1:6333 vs chemin local). Toute evolution
# de la config devait etre faite DEUX FOIS : bombe a retardement.
#
# Precedence EXPLICITE (identique pour les deux surfaces) :
#   env SEMANTIC_ENABLED / SEMANTIC_THRESHOLD / SEMANTIC_RELAX_THRESHOLD
#     > fichier proprietaire semantic_cache.json
#       > section "cache" de icycache.gateway.json (fallback, cle par cle)
#
# Aucune valeur n'est ecrasee en silence : le fallback gateway ne s'applique
# QUE si le fichier proprietaire ne definit pas la cle.
# =============================================================================
SEMANTIC_ENV_KEYS = ("SEMANTIC_ENABLED", "SEMANTIC_THRESHOLD", "SEMANTIC_RELAX_THRESHOLD")


def _semantic_cfg_path() -> Optional[Path]:
    """Chemin du fichier proprietaire. Env ICYCACHE_SEMANTIC_CONFIG prioritaire."""
    env_path = os.environ.get("ICYCACHE_SEMANTIC_CONFIG")
    if env_path:
        return Path(env_path)
    try:
        return Path(_CONFIG_FILE).parent / "semantic_cache.json"
    except Exception:
        return None


def resolve_semantic_cfg(gateway_cache: Optional[Dict[str, Any]] = None,
                         config_file: Optional[str] = None) -> Dict[str, Any]:
    """Resout la config semantique. Meme resultat pour TOUTES les surfaces.

    Args:
        gateway_cache: section "cache" de la config gateway (fallback).
        config_file: chemin du fichier proprietaire (defaut: a cote de la config
            gateway). Permet a un appelant (mcp_server) de pointer explicitement.

    Retourne un dict normalise avec les cles attendues par SemanticLookup :
    semantic_enabled, semantic_threshold, semantic_relax_threshold,
    semantic_embed_url, semantic_embed_model, qdrant_url,
    semantic_promote_to_exact.
    """
    cfg: Dict[str, Any] = {}

    path = Path(config_file) if config_file else _semantic_cfg_path()
    if path is not None and path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg = {k: v for k, v in data.items() if not str(k).startswith("_")}
        except Exception:
            logger.warning("config semantique illisible: %s", path)

    # Fallback gateway : uniquement si la cle n'est PAS definie par le fichier
    # proprietaire. Aucune valeur du fichier proprietaire n'est ecrasee.
    gw = gateway_cache or {}
    if "semantic_enabled" not in cfg:
        cfg["semantic_enabled"] = bool(gw.get("enable_semantic", False))
    if "semantic_threshold" not in cfg:
        try:
            cfg["semantic_threshold"] = float(gw.get("semantic_threshold", 0.95))
        except (TypeError, ValueError):
            cfg["semantic_threshold"] = 0.95
    if "semantic_relax_threshold" not in cfg:
        try:
            cfg["semantic_relax_threshold"] = float(gw.get("semantic_relax_threshold", 0.82))
        except (TypeError, ValueError):
            cfg["semantic_relax_threshold"] = 0.82

    # Env : prioritaire sur tout le reste.
    env_sem = (os.environ.get("SEMANTIC_ENABLED") or "").strip().lower()
    if env_sem:
        cfg["semantic_enabled"] = env_sem in ("1", "true", "yes", "on")
    for env_key, cfg_key in (("SEMANTIC_THRESHOLD", "semantic_threshold"),
                             ("SEMANTIC_RELAX_THRESHOLD", "semantic_relax_threshold")):
        raw = os.environ.get(env_key)
        if raw:
            try:
                cfg[cfg_key] = float(raw)
            except ValueError:
                pass

    return cfg


def build_semantic_lookup(cfg: Dict[str, Any], store=None, embedder=None):
    """Construit la couche semantique. None si desactive ou indisponible."""
    if not (cfg or {}).get("semantic_enabled", False):
        return None
    try:
        # qdrant_url peut etre un path local (pas de http) ou une URL HTTP
        qdrant_loc = cfg.get("qdrant_url", "D:/IcyCache/db/qdrant_local")
        st = store or SemanticStore(qdrant_loc)
        if not getattr(st, "available", True):
            logger.info("Qdrant indisponible - cache semantique ignore")
            return None
        return SemanticLookup(cfg, store=st, embedder=embedder)
    except Exception as e:
        logger.warning("Cache semantique indisponible (%s) - desactive", e)
        return None
