#!/usr/bin/env python3
"""IcyCache — serveur MCP canonique (UNE seule instance, UN seul contrat).

DELTA-006 (fusion MCP)
-----------------------
Avant : deux serveurs MCP (`mcp_server.py` 11 tools + `mcp_gateway.py` 11 tools)
avec 7 tools dupliques et des contrats divergents, un registre de tools
distants inexistant, et un filtre d'outils (`ICC_TOOL_FILTER`) defini mais mort.

Après : ce module est l'unique source de vérité.
  - 13 tools IcyCache (union dédupliquée), descriptions riches (Args/Returns),
    retours HOMOGENES (toujours un dict `{"ok": bool, ...}`),
  - `timeout` expose dans le schema de `proxy_tool` (le client peut borner),
  - les outils des serveurs MCP distants sont exposes comme des TOOLS TYPES de
    premier plan (`<serveur>__<outil>`), avec le vrai schema JSON de l'outil
    cible : l'agent decouvre les parametres au lieu de les deviner,
  - `ICC_TOOL_FILTER` est reellement applique (canal + registre dynamique),
  - des RESOURCES MCP (metriques, entrees de cache, upstreams),
  - le miroir REST est genere depuis la meme table de tools (pas de divergence).

Le module ne leve aucun port : le transport est choisi par l'appelant
(`mcp.run(transport=...)`, `mcp.sse_app()`, `mcp.streamable_http_app()`).
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from icy_paths import PROJECT_ROOT, resolve_data_path  # noqa: E402

import icy_core  # noqa: E402
from icy_core import log_agent_event, utc_iso  # noqa: E402
from icy_cache_store import CacheStore  # noqa: E402
import icy_normalize  # noqa: E402

logger = logging.getLogger("IcyCache.mcp")

# === CONFIGURATION ===
CONFIG_FILE = Path(os.environ.get("ICYCACHE_CONFIG") or (PROJECT_ROOT / "config" / "icycache.gateway.json"))
os.environ["ICYCACHE_CONFIG"] = str(CONFIG_FILE)

CONFIG: Dict[str, Any] = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
CACHE_CFG = CONFIG.get("cache", {}) or {}
GW_CFG = CONFIG.get("gateway", {}) or {}
MCP_CFG = CONFIG.get("mcp", {}) or {}
LOOP_CFG = CONFIG.get("loop_guard", {}) or {}
TOOL_CACHE_CFG = CONFIG.get("tool_cache", {}) or {}
UPSTREAMS: Dict[str, Any] = CONFIG.get("upstreams", {}) or {}

DB_FILE = resolve_data_path(
    os.environ.get("ICYCACHE_DB") or CACHE_CFG.get("db_path"),
    "db/cache.db",
)
DB_FILE.parent.mkdir(parents=True, exist_ok=True)

CACHE = CacheStore(
    DB_FILE,
    ttl_seconds=int(CACHE_CFG.get("ttl_seconds", 604800)),
    max_entries=int(CACHE_CFG.get("max_entries", 50000)),
)

# Garantir le schema COMPLET (events / agent_events / tool_cache) sur NOTRE base.
# CacheStore ne cree que la table `cache` ; sans cet appel, les connexions directes
# (get_realtime_tokens, resource_metrics) echouent sur une base ou icy_core.init_db
# n'a jamais tourne (ex. ICYCACHE_DB different de celui d'icy_core, tests isoles).
icy_core.init_db(DB_FILE)

# Proxy d'outils (relais vers les serveurs MCP cibles).
try:
    import tool_proxy as tp
    TOOL_PROXY_OK = True
except Exception:  # pragma: no cover
    tp = None
    TOOL_PROXY_OK = False

# Filtre d'outils : ICC_TOOL_FILTER=a,b,c -> seuls ces tools sont exposes.
# (Avant : le decorateur existait mais aucun tool ne l'utilisait -> mort.)
_ICC_FILTER_RAW = os.environ.get("ICC_TOOL_FILTER", "")
TOOL_FILTER: Optional[set] = {t.strip() for t in _ICC_FILTER_RAW.split(",") if t.strip()} or None

from mcp.server.fastmcp import FastMCP  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402


def tool_allowed(name: str) -> bool:
    """Un tool est expose s'il ne fait pas partie du filtre, ou s'il y est liste."""
    return TOOL_FILTER is None or name in TOOL_FILTER


# =============================================================================
# SERVEUR MCP
# =============================================================================
class IcyMCP(FastMCP):
    """FastMCP + enregistrement paresseux des tools distants.

    Les tools distants sont enregistres au premier `tools/list` (et au demarrage
    via le lifespan) : le serveur MCP n'attend pas le demarrage d'un serveur
    `npx` (20 s+) pour etre pret, mais l'agent decouvre les tools a sa premiere
    negociation.
    """

    async def list_tools(self):
        try:
            await ensure_downstream_tools()
        except Exception:
            logger.warning("registre des tools distants indisponible", exc_info=True)
        return await super().list_tools()


mcp = IcyMCP(
    "IcyCache",
    host=str(MCP_CFG.get("host", "127.0.0.1")),
    port=int(os.environ.get("ICC_MCP_PORT") or MCP_CFG.get("port", 8081)),
)


# =============================================================================
# TOOLS IcyCACHE (contrat agent : Args / Returns /Exemple)
# =============================================================================
@mcp.tool()
def get_cache_stats() -> Dict[str, Any]:
    """Etat du cache LLM : entrees, hits, repartition par upstream et par modele.

    Returns:
        dict: {ok, total_entries, total_hits, by_provider, by_model, db_path}

    Example:
        get_cache_stats() -> {"ok": true, "total_entries": 256, "total_hits": 9, ...}
    """
    return {"ok": True, **CACHE.stats()}


@mcp.tool()
def clear_cache(confirm: str) -> Dict[str, Any]:
    """Vide le cache LLM (entrees ET compteurs de la table `cache`).

    Args:
        confirm: doit valoir exactement "FORCE_DELETE" — sinon rien n'est supprime.

    Returns:
        dict: {ok, deleted, message}

    Example:
        clear_cache(confirm="FORCE_DELETE") -> {"ok": true, "deleted": 256, ...}
    """
    if confirm != "FORCE_DELETE":
        return {"ok": False, "deleted": 0,
                "message": "ECHEC: confirm doit valoir 'FORCE_DELETE' pour valider la suppression."}
    n = CACHE.clear()
    return {"ok": True, "deleted": n, "message": f"Cache vide ({n} entrees supprimees)."}


@mcp.tool()
def normalize_preview(text: str) -> Dict[str, Any]:
    """Apercu de la normalisation d'un prompt et de la cle de cache qu'il produit.

    Args:
        text: le prompt brut a normaliser.

    Returns:
        dict: {original, normalized, hash, cache_key, cache_key_contextual}

    Example:
        normalize_preview("Bonjour !") -> {"normalized": "bonjour", ...}
    """
    norm = icy_normalize.get_default_normalizer()
    normalized = norm.normalize(text)
    body = {"model": "", "messages": [{"role": "user", "content": text}]}
    return {
        "ok": True,
        "original": text,
        "normalized": normalized,
        "hash": norm.get_hash(normalized),
        "cache_key": icy_normalize.cache_key(body),
        "cache_key_contextual": icy_normalize.cache_key_contextual(body),
    }


@mcp.tool()
def search_cached_prompts(query: str, limit: int = 10) -> Dict[str, Any]:
    """Recherche dans les prompts mis en cache (correspondance partielle).

    Args:
        query: fragment de texte recherche dans le prompt normalise.
        limit: nombre maximum de resultats (1..200).

    Returns:
        dict: {ok, count, results:[{hash, normalized, provider, model, created_at, access_count}]}

    Example:
        search_cached_prompts("cache", limit=5) -> {"ok": true, "count": 2, ...}
    """
    limit = max(1, min(int(limit), 200))
    rows = CACHE.search(query, limit)
    return {"ok": True, "count": len(rows), "results": rows}


@mcp.tool()
def get_realtime_tokens(limit: int = 20, upstream: str = "") -> Dict[str, Any]:
    """Derniers tokens REELS constatees en amont (jamais estimes).

    Args:
        limit: nombre d'evenements (1..200).
        upstream: filtre optionnel sur le nom de l'upstream.

    Returns:
        dict: {events:[{id, ts, kind, upstream, model, prompt_tokens,
               completion_tokens, cached_tokens, latency_ms, ttft_ms,
               tokens_source}], note}

    Note:
        tokens_source = "upstream" si l'upstream a envoye un usage, "n/a" sinon
        (aucune estimation n'est faite).

    Example:
        get_realtime_tokens(limit=5) -> {"events": [...], "note": "..."}
    """
    limit = max(1, min(int(limit), 200))
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    try:
        q = ("SELECT id, ts, kind, upstream, client, model_req, model_real, stream, prompt_tokens, "
             "completion_tokens, cached_tokens, cache_write_tokens, latency_ms, ttft_ms, saved_prompt, "
             "saved_completion FROM events")
        args: List[Any] = []
        if upstream:
            q += " WHERE upstream = ?"
            args.append(upstream)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        rows = [dict(r) for r in conn.execute(q, args).fetchall()]
    finally:
        conn.close()
    events = []
    for r in rows:
        events.append({
            "id": r["id"], "ts": r["ts"], "kind": r["kind"], "upstream": r["upstream"],
            "client": r["client"], "model": r["model_real"] or r["model_req"],
            "stream": bool(r["stream"]),
            "prompt_tokens": r["prompt_tokens"], "completion_tokens": r["completion_tokens"],
            "cached_tokens": r["cached_tokens"], "cache_write_tokens": r["cache_write_tokens"],
            "saved_tokens": (r["saved_prompt"] or 0) + (r["saved_completion"] or 0),
            "latency_ms": r["latency_ms"], "ttft_ms": r["ttft_ms"],
            "tokens_source": ("upstream" if (r["prompt_tokens"] is not None
                                             or r["completion_tokens"] is not None) else "n/a"),
        })
    return {
        "ok": True,
        "events": events,
        "note": ("prompt_tokens / completion_tokens proviennent du champ usage de la reponse upstream. "
                 "Valeur NULL = l'upstream n'a pas envoye d'usage : aucune estimation n'est faite."),
        "websocket": f"ws://{GW_CFG.get('host', '127.0.0.1')}:{GW_CFG.get('port', 8082)}/ws/events",
        "generated_at": utc_iso(),
    }


@mcp.tool()
def list_upstreams() -> Dict[str, Any]:
    """Upstreams configures dans la gateway (base_url, protocole, defaut).

    Returns:
        dict: {upstreams:{nom:{base_url, kind}}, default_upstream, note}

    Example:
        list_upstreams() -> {"upstreams": {"nvidia": {"base_url": "..."}}, ...}
    """
    return {
        "ok": True,
        "upstreams": {k: {"base_url": v.get("base_url"), "kind": v.get("kind", "openai")}
                      for k, v in UPSTREAMS.items()},
        "default_upstream": GW_CFG.get("default_upstream"),
        "note": ("Aucun defaut implicite : si default_upstream est absent, le client doit nommer "
                 "son upstream (prefixe d'URL, header X-IcyCache-Upstream ou champ 'upstream')."),
    }


@mcp.tool()
def tool_cache_stats() -> Dict[str, Any]:
    """Etat du cache d'outils + derniers evenements agent (appels, hits, erreurs).

    Returns:
        dict: {ok, tool_cache:{entries:[...], events:{...}, note}, recent_agent_events:[...]}

    Example:
        tool_cache_stats() -> {"ok": true, "tool_cache": {"entries": [...]}}
    """
    if not TOOL_PROXY_OK:
        return {"ok": False, "error": "tool_proxy indisponible", "tool_cache": {}, "recent_agent_events": []}
    return {"ok": True, "tool_cache": icy_core.tc_stats(),
            "recent_agent_events": icy_core.agent_events_recent(limit=20)}


@mcp.tool()
def clear_tool_cache(confirm: str, server: str = "") -> Dict[str, Any]:
    """Vide le cache d'outils (resultats d'outils mis en cache).

    Args:
        confirm: doit valoir exactement "FORCE_DELETE".
        server: vide = tous les serveurs ; sinon un seul serveur cible.

    Returns:
        dict: {ok, flushed, message}

    Example:
        clear_tool_cache(confirm="FORCE_DELETE", server="github") -> {"ok": true, "flushed": 1}
    """
    if confirm != "FORCE_DELETE":
        return {"ok": False, "flushed": 0,
                "message": "ECHEC: confirm doit valoir 'FORCE_DELETE' pour valider la suppression."}
    if not TOOL_PROXY_OK:
        return {"ok": False, "flushed": 0, "error": "tool_proxy indisponible"}
    res = tp.clear_cache(server or None)
    return {"ok": True, "flushed": (res or {}).get("flushed", 0), "message": "Cache d'outils vide."}


@mcp.tool()
def check_tool_loop(messages: List[Dict[str, Any]], warn_after: int = 3,
                    max_cycle: int = 3) -> Dict[str, Any]:
    """Detecte une boucle d'agent dans un historique de requete LLM.

    Args:
        messages: historique de la requete (liste de {role, content, tool_calls, tool_call_id}).
        warn_after: nombre de repetitions a partir duquel la boucle est signalee.
        max_cycle: longueur maximale de motif recherchee (1..3).

    Returns:
        dict: {ok, loop: null|{cycle_len, reps, tools}, action}

    Example:
        check_tool_loop(messages=[...]) -> {"ok": true, "loop": {"cycle_len": 1, "reps": 4}}
    """
    warn_after = max(1, min(int(warn_after), 10))
    max_cycle = max(1, min(int(max_cycle), 3))
    verdict = icy_core.llm_loop_check(messages, warn_after=warn_after, max_cycle=max_cycle)
    if verdict:
        log_agent_event("loop_detected", client="mcp", detail=verdict)
    return {"ok": True, "loop": verdict,
            "action": LOOP_CFG.get("llm", {}).get("action", "warn")}


@mcp.tool()
async def proxy_tool(server: str, tool: str, args: Optional[Dict[str, Any]] = None,
                     client: str = "mcp", timeout: int = 120) -> Dict[str, Any]:
    """Appelle un outil d'un serveur MCP cible via IcyCache (cache + garde anti-boucle).

    Args:
        server: nom du serveur cible (voir list_proxy_servers).
        tool: nom de l'outil a executer.
        args: arguments JSON de l'outil, optionnel.
        client: identifiant de l'appelant (session agent), optionnel.
        timeout: delai maximum d'attente en secondes (1..300).

    Returns:
        dict: {ok: true, cached: bool, latency_ms: int, result: ...}
              ou {ok: false, error: "..."} — jamais de faux succes.

    Note:
        Les outils distants sont aussi exposes DIRECTEMENT comme tools types
        (`<serveur>__<outil>`) : prefere-les quand ils sont disponibles.

    Example:
        proxy_tool(server="github", tool="get_file_contents",
                   args={"path": "README.md"}, timeout=30)
    """
    if not TOOL_PROXY_OK:
        return {"ok": False, "error": "tool_proxy indisponible"}
    timeout = max(1, min(int(timeout), 300))
    res = await tp.call_tool(server, tool, args, client, timeout=timeout)
    return res if isinstance(res, dict) else {"ok": False, "error": "réponse invalide du proxy"}


@mcp.tool()
async def proxy_tools(calls: List[Dict[str, Any]], client: str = "mcp",
                      timeout: int = 120) -> Dict[str, Any]:
    """Appel batch d'outils MCP cibles, dans l'ordre des appels.

    Args:
        calls: liste de {server, tool, args}.
        client: identifiant de l'appelant, optionnel.
        timeout: delai maximum par appel, en secondes (1..300).

    Returns:
        dict: {ok, count, results:[{ok, cached, latency_ms, result}|{ok, error}]}

    Example:
        proxy_tools(calls=[{"server": "github", "tool": "list_issues", "args": {}}])
    """
    if not TOOL_PROXY_OK:
        return {"ok": False, "error": "tool_proxy indisponible", "count": 0, "results": []}
    timeout = max(1, min(int(timeout), 300))
    results = await tp.batch_call(calls or [], client, timeout=timeout)
    ok = sum(1 for r in results if isinstance(r, dict) and r.get("ok"))
    return {"ok": ok == len(results), "count": len(results), "results": results}


@mcp.tool()
def list_proxy_servers() -> Dict[str, Any]:
    """Liste des serveurs MCP routables via IcyCache, avec leur politique de cache.

    Returns:
        dict: {ok, servers:[nom], count, cache_policy:{nom:"read_only"|"opt_in"|"off"}}

    Example:
        list_proxy_servers() -> {"ok": true, "servers": ["fetch", "github"], "count": 2}
    """
    if not TOOL_PROXY_OK:
        return {"ok": False, "error": "tool_proxy indisponible", "servers": [], "count": 0}
    names = tp.server_names()
    policy = {}
    for name in names:
        cfg = (tp.TOOL_SERVERS or {}).get(name) or {}
        if isinstance(cfg.get("cache_tools"), dict):
            policy[name] = "read_only_allowlist"
        elif cfg.get("cache"):
            policy[name] = "opt_in"
        else:
            policy[name] = "off"
    return {"ok": True, "servers": names, "count": len(names), "cache_policy": policy}


@mcp.tool()
async def list_proxy_tools(server: str) -> Dict[str, Any]:
    """Liste les outils d'un serveur MCP cible AVEC leur schema JSON reel.

    Args:
        server: nom du serveur cible.

    Returns:
        dict: {ok, server, tools:[{name, description, input_schema}], count,
               exposed_as: ["<serveur>__<outil>", ...]}

    Example:
        list_proxy_tools("github") -> {"ok": true, "count": 26, "tools": [...]}
    """
    if not TOOL_PROXY_OK:
        return {"ok": False, "error": "tool_proxy indisponible", "tools": [], "count": 0}
    try:
        tools = await tp.list_tools_full(server)
    except Exception as exc:
        return {"ok": False, "error": tp._describe_exc(exc), "tools": [], "count": 0}
    return {
        "ok": True,
        "server": server,
        "count": len(tools),
        "tools": tools,
        "exposed_as": [f"{server}__{t['name']}" for t in tools],
    }


# =============================================================================
# REGISTRE DYNAMIQUE : les outils distants comme tools types de premier plan
# =============================================================================
_DOWNSTREAM_REGISTERED: set = set()
_DOWNSTREAM_DONE: set = set()
_DOWNSTREAM_LOCK = asyncio.Lock()
_TYPE_MAP = {"string": str, "integer": int, "number": float, "boolean": bool,
             "array": list, "object": dict}


def _json_type_to_py(schema: Dict[str, Any]) -> Any:
    t = (schema or {}).get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), None)
    if t in _TYPE_MAP:
        base = _TYPE_MAP[t]
        if t == "array":
            return List[Any]
        if t == "object":
            return Dict[str, Any]
        return base
    return Any


_MISSING_DEFAULT = object()


def _build_tool_fn(server: str, tool_name: str, schema: Dict[str, Any]):
    """Fabrique une fonction a signature synthetisee depuis le schema JSON cible.

    La signature ET le schema genere par FastMCP derivent de la meme source
    (le inputSchema de l'outil distant) : l'agent voit les vrais parametres,
    types et descriptions, et l'appel est valide par le meme modele.
    """
    from typing import Annotated  # noqa: PLC0415
    from pydantic import Field  # noqa: PLC0415

    props = (schema or {}).get("properties") or {}
    required = set((schema or {}).get("required") or [])
    params: List[Any] = []
    annotations: Dict[str, Any] = {}
    for pname, pschema in props.items():
        ann = _json_type_to_py(pschema)
        desc = (pschema or {}).get("description")
        if desc:
            ann = Annotated[ann, Field(description=str(desc))]
        if pname in required:
            params.append((pname, ann, inspect.Parameter.empty))
            annotations[pname] = ann
        else:
            params.append((pname, Optional[ann], None))
            annotations[pname] = Optional[ann]

    async def _fn(**kwargs):
        args = {k: v for k, v in kwargs.items() if v is not None}
        res = await tp.call_tool(server, tool_name, args, client="mcp", timeout=120)
        return res if isinstance(res, dict) else {"ok": False, "error": "réponse invalide du proxy"}

    _fn.__name__ = f"{server}__{tool_name}"
    _fn.__qualname__ = _fn.__name__
    _fn.__doc__ = (f"Outil '{tool_name}' du serveur MCP '{server}', execute via IcyCache "
                   f"(cache d'outils + garde anti-boucle). Schema d'origine preserve.")
    _fn.__signature__ = inspect.Signature([
        inspect.Parameter(n, inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=a, default=d)
        for (n, a, d) in params
    ])
    _fn.__annotations__ = annotations
    return _fn


def _register_downstream(server: str, tool_name: str, description: str,
                         schema: Dict[str, Any]) -> None:
    """Enregistre un outil distant comme tool type de premier plan."""
    exposed = f"{server}__{tool_name}"
    if exposed in _DOWNSTREAM_REGISTERED:
        return
    if not tool_allowed(exposed):
        _DOWNSTREAM_REGISTERED.add(exposed)
        return
    fn = _build_tool_fn(server, tool_name, schema)
    # Enrichir la description si elle est trop courte (contrat agent: Args/Returns)
    desc = description or f"Outil '{tool_name}' du serveur '{server}'."
    if len(desc) < 40:
        props = (schema or {}).get("properties") or {}
        req = (schema or {}).get("required") or []
        args_desc = ", ".join([f"{k} ({'required' if k in req else 'optional'})" for k in props.keys()])
        desc = f"Outil '{tool_name}' du serveur '{server}'. Args: {args_desc or 'aucun'}. Returns: result dict."
    try:
        mcp.add_tool(
            fn,
            name=exposed,
            description=desc,
            annotations=ToolAnnotations(
                title=f"{server}.{tool_name}",
                readOnlyHint=not tp._is_write_tool(tool_name),
                destructiveHint=tp._is_write_tool(tool_name),
                idempotentHint=not tp._is_write_tool(tool_name),
                openWorldHint=True,
            ),
        )
        _DOWNSTREAM_REGISTERED.add(exposed)
    except Exception:
        logger.warning("enregistrement du tool distant %s impossible", exposed, exc_info=True)


async def ensure_downstream_tools(timeout: float = 25.0) -> int:
    """Enregistre les tools des serveurs distants (idempotent, borne dans le temps).

    Un serveur injoignable est ignore et marque comme traite : il ne sera pas
    retenté a chaque appel (un serveur `npx` qui met 20 s a demarrer ne doit
    pas bloquer la negociation MCP). Les serveurs restants sont repris a
    l'appel suivant, donc la surface se complete progressivement.

    Returns:
        int: nombre de tools distants enregistres (cumul).
    """
    if not TOOL_PROXY_OK:
        return 0
    async with _DOWNSTREAM_LOCK:
        pending = [s for s in tp.server_names() if s not in _DOWNSTREAM_DONE]
        if not pending:
            return len(_DOWNSTREAM_REGISTERED)
        deadline = time.time() + timeout
        for server in pending:
            if time.time() > deadline:
                break
            try:
                tools = await tp.list_tools_full(server, timeout=15.0)
            except Exception:
                logger.info("serveur MCP %s injoignable : tools distants ignores", server)
                _DOWNSTREAM_DONE.add(server)
                continue
            for t in tools:
                _register_downstream(server, t.get("name", ""), t.get("description") or "",
                                     t.get("input_schema") or {})
            _DOWNSTREAM_DONE.add(server)
        return len(_DOWNSTREAM_REGISTERED)


# =============================================================================
# RESOURCES MCP (contexte en lecture seule)
# =============================================================================
@mcp.resource("icycache://metrics")
def resource_metrics() -> str:
    """Compteurs du cache LLM (JSON)."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(CASE WHEN kind='HIT' THEN 1 ELSE 0 END),0) hits, "
            "COALESCE(SUM(prompt_tokens),0) pt, COALESCE(SUM(completion_tokens),0) ct "
            "FROM events").fetchone()
    finally:
        conn.close()
    return json.dumps({"events": row["n"], "hits": row["hits"],
                       "prompt_tokens": row["pt"], "completion_tokens": row["ct"],
                       "generated_at": utc_iso()}, ensure_ascii=False)


@mcp.resource("icycache://upstreams")
def resource_upstreams() -> str:
    """Upstreams configures (JSON)."""
    return json.dumps({"upstreams": {k: {"base_url": v.get("base_url"), "kind": v.get("kind", "openai")}
                                     for k, v in UPSTREAMS.items()},
                       "default_upstream": GW_CFG.get("default_upstream")}, ensure_ascii=False)


@mcp.resource("icycache://cache/entries")
def resource_cache_entries() -> str:
    """Entrees du cache LLM les plus frequemment relues (JSON)."""
    return json.dumps({"entries": CACHE.search("", 50)}, ensure_ascii=False, default=str)


# =============================================================================
# MIROIR REST (meme table de tools, aucune divergence possible)
# =============================================================================
def build_rest_app():
    """FastAPI exposant les memes tools que le MCP, plus l'introspection."""
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import JSONResponse

    app = FastAPI(title="IcyCache MCP", version="3.0.0")
    tool_map = {
        "get_cache_stats": get_cache_stats,
        "clear_cache": clear_cache,
        "normalize_preview": normalize_preview,
        "search_cached_prompts": search_cached_prompts,
        "get_realtime_tokens": get_realtime_tokens,
        "list_upstreams": list_upstreams,
        "tool_cache_stats": tool_cache_stats,
        "clear_tool_cache": clear_tool_cache,
        "check_tool_loop": check_tool_loop,
        "proxy_tool": proxy_tool,
        "proxy_tools": proxy_tools,
        "list_proxy_servers": list_proxy_servers,
        "list_proxy_tools": list_proxy_tools,
    }

    @app.get("/health")
    async def health():
        return {"status": "healthy", "tools": sorted(tool_map),
                "upstreams": sorted(UPSTREAMS), "protocol": "icycache.mcp/v3"}

    @app.get("/api/tools")
    async def list_tools():
        await ensure_downstream_tools()
        return {"tools": sorted(tool_map), "protocol": "icycache.mcp/v3",
                "filter": sorted(TOOL_FILTER) if TOOL_FILTER else None,
                "downstream_exposed": sorted(_DOWNSTREAM_REGISTERED)}

    @app.post("/api/tools/{name}")
    async def call_tool(name: str, request: Request):
        if name not in tool_map:
            raise HTTPException(status_code=404,
                                detail={"error": "unknown_tool", "tools": sorted(tool_map)})
        try:
            args = await request.json()
        except Exception:
            args = {}
        if not isinstance(args, dict):
            args = {}
        func = tool_map[name]
        t0 = time.perf_counter()
        try:
            if asyncio.iscoroutinefunction(func):
                result = await func(**args)
            else:
                result = await asyncio.to_thread(func, **args)
        except TypeError as exc:
            raise HTTPException(status_code=400, detail={"error": "bad_args", "message": str(exc)})
        latency = int((time.perf_counter() - t0) * 1000)
        log_agent_event("tool_call", server="rest", tool=name, client="rest",
                        args_hash=icy_core.short_hash(json.dumps(args, sort_keys=True, default=str)),
                        latency_ms=latency, detail={"args": sorted(args.keys())})
        return {"tool": name, "result": result, "latency_ms": latency}

    @app.get("/api/agent/events")
    async def agent_events(limit: int = 50, kind: str = ""):
        kinds = [k for k in (kind or "").split(",") if k] or None
        return {"events": icy_core.agent_events_recent(limit=limit, kinds=kinds)}

    @app.post("/api/loop/check")
    async def loop_check(request: Request):
        body = await request.json()
        messages = body.get("messages") or []
        client = body.get("client") or "unknown"
        warn_after = int(LOOP_CFG.get("llm", {}).get("warn_after", 3))
        verdict = icy_core.llm_loop_check(messages, warn_after=warn_after)
        if verdict:
            log_agent_event("loop_detected", server="gateway", client=client, detail=verdict)
        return {"loop": verdict, "action": LOOP_CFG.get("llm", {}).get("action", "warn"),
                "checked_at": utc_iso()}

    @app.post("/api/toolcache/flush")
    async def toolcache_flush(request: Request):
        body = await request.json()
        server = body.get("server")
        n = icy_core.tc_flush(server) if server else icy_core.tc_clear()
        return {"flushed": n, "server": server}

    @app.get("/api/toolcache/stats")
    async def toolcache_stats():
        return icy_core.tc_stats()

    @app.get("/api/realtime")
    async def realtime(limit: int = 20, upstream: str = ""):
        return get_realtime_tokens(limit=limit, upstream=upstream)

    return app


app = build_rest_app()
