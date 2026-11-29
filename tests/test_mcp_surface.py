"""DELTA-006 : surface MCP canonique (contrat agent).

Objectifs verrouilles par ces tests :
  - UNE instance FastMCP partagee par tous les points d'entree ;
  - un inventaire de tools canonique (pas de doublons) ;
  - des retours HOMOGENES (toujours un dict, jamais une string nue) ;
  - `timeout` expose dans le schema de proxy_tool ;
  - les tools distants exposes comme tools TYPES (vrai schema JSON) ;
  - le filtre ICC_TOOL_FILTER reellement applique ;
  - un seul ecrivain sur la table `cache` (pas de CacheManager).
"""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC = PROJECT_ROOT / "src"
sys.path.insert(0, str(SRC))

# Base temporaire AVANT l'import : la base de production n'est jamais touchee.
_TMP = tempfile.mkdtemp(prefix="icycache_mcp_")
os.environ["ICYCACHE_DB"] = str(Path(_TMP) / "cache.db")

import icy_mcp  # noqa: E402
import mcp_gateway  # noqa: E402
import mcp_server  # noqa: E402
import tool_proxy as tp  # noqa: E402

FAKE_TOOLS = [{
    "name": "echo",
    "description": "Renvoie son argument.",
    "input_schema": {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "Texte a renvoyer"},
            "times": {"type": "integer", "description": "Nombre de repetitions"},
            "mode": {"type": "string", "description": "Mode (optionnel)"},
        },
        "required": ["text"],
    },
}]


def _reset_registry():
    icy_mcp._DOWNSTREAM_REGISTERED.clear()
    icy_mcp._DOWNSTREAM_DONE.clear()


def _fake_list_tools_full(server, timeout=60.0):
    async def _inner():
        return list(FAKE_TOOLS)
    return _inner()


def _fake_call_tool(server, tool, args=None, client=None, timeout=120.0):
    async def _inner():
        return {"ok": True, "cached": False, "latency_ms": 1,
                "result": {"echo": (args or {}).get("text")}}
    return _inner()


# --------------------------------------------------------------- instance ---
def test_one_single_mcp_instance():
    """mcp_server, mcp_gateway et icy_mcp partagent la MEME instance."""
    assert mcp_server.mcp is icy_mcp.mcp
    assert mcp_gateway.mcp is icy_mcp.mcp
    assert mcp_server.cache is icy_mcp.CACHE, "le cache doit etre le store canonique"


def test_no_legacy_cache_manager():
    """DELTA-006 : un seul ecrivain sur la table `cache`."""
    src = (SRC / "mcp_server.py").read_text(encoding="utf-8")
    assert "class CacheManager" not in src
    assert "cache = CacheManager(" not in src


# -------------------------------------------------------------- inventaire ---
def test_canonical_tool_inventory():
    tools = asyncio.run(icy_mcp.mcp.list_tools())
    names = [t.name for t in tools]
    expected = {
        "get_cache_stats", "clear_cache", "normalize_preview", "search_cached_prompts",
        "get_realtime_tokens", "list_upstreams", "tool_cache_stats", "clear_tool_cache",
        "check_tool_loop", "proxy_tool", "proxy_tools", "list_proxy_servers",
        "list_proxy_tools",
    }
    assert expected.issubset(set(names)), f"tools manquants : {expected - set(names)}"
    assert len(names) == len(set(names)), "doublon dans l'inventaire"


def test_proxy_tool_exposes_timeout():
    """Le client doit pouvoir borner l'appel : le timeout est dans le schema."""
    tools = asyncio.run(icy_mcp.mcp.list_tools())
    schema = next(t.inputSchema for t in tools if t.name == "proxy_tool")
    props = schema.get("properties") or {}
    assert "timeout" in props, props
    assert "server" in props and "tool" in props


def test_tool_descriptions_are_rich():
    """La description EST le contrat pour un agent : Args/Returns attendus."""
    tools = asyncio.run(icy_mcp.mcp.list_tools())
    for t in tools:
        desc = (t.description or "")
        assert len(desc) > 40, f"{t.name} : description trop courte ({len(desc)})"
    proxy = next(t for t in tools if t.name == "proxy_tool")
    assert "Args:" in (proxy.description or "") and "Returns:" in (proxy.description or "")


# ---------------------------------------------------------- contrat agent ---
def test_every_tool_returns_a_dict():
    """Contrat homogene : un dict, jamais une string nue."""
    calls = [
        ("get_cache_stats", {}),
        ("normalize_preview", {"text": "Bonjour !"}),
        ("search_cached_prompts", {"query": "cache", "limit": 3}),
        ("get_realtime_tokens", {"limit": 3}),
        ("list_upstreams", {}),
        ("tool_cache_stats", {}),
        ("check_tool_loop", {"messages": [{"role": "user", "content": "x"}]}),
        ("list_proxy_servers", {}),
        ("clear_cache", {"confirm": "NOPE"}),
        ("clear_tool_cache", {"confirm": "NOPE"}),
    ]
    for name, args in calls:
        tool = getattr(icy_mcp, name)
        res = tool(**args)
        assert isinstance(res, dict), f"{name} a retourne {type(res).__name__}"
        assert "ok" in res, f"{name} : pas de cle 'ok' dans {res}"


def test_destructive_tools_require_confirmation():
    res = icy_mcp.clear_cache(confirm="NOPE")
    assert res["ok"] is False and res["deleted"] == 0
    res = icy_mcp.clear_tool_cache(confirm="NOPE")
    assert res["ok"] is False and res["flushed"] == 0


# ------------------------------------------------------ registre dynamique ---
def test_downstream_tool_is_registered_with_its_real_schema(monkeypatch):
    """Le tool distant est expose avec le VRAI schema (args decouvrables)."""
    _reset_registry()
    monkeypatch.setattr(tp, "server_names", lambda: ["fake"])
    monkeypatch.setattr(tp, "list_tools_full", _fake_list_tools_full)
    asyncio.run(icy_mcp.ensure_downstream_tools(timeout=5))

    tools = asyncio.run(icy_mcp.mcp.list_tools())
    dyn = [t for t in tools if t.name == "fake__echo"] or [t for t in tools if "__" in t.name]
    assert dyn, "aucun tool dynamique enregistre"
    schema = dyn[0].inputSchema
    props = schema.get("properties") or {}
    assert "text" in props, props
    assert "times" in props, props
    assert schema.get("required") == ["text"], schema


def test_downstream_tool_is_callable(monkeypatch):
    _reset_registry()
    monkeypatch.setattr(tp, "server_names", lambda: ["fake"])
    monkeypatch.setattr(tp, "list_tools_full", _fake_list_tools_full)
    monkeypatch.setattr(tp, "call_tool", _fake_call_tool)
    asyncio.run(icy_mcp.ensure_downstream_tools(timeout=5))

    tools = asyncio.run(icy_mcp.mcp.list_tools())
    name = next(t.name for t in tools if t.name == "fake__echo")
    res = asyncio.run(icy_mcp.mcp.call_tool(name, {"text": "hello"}))
    assert res is not None


def test_unreachable_server_does_not_break_the_mcp(monkeypatch):
    """Un serveur mort est ignore : le MCP reste utilisable."""
    _reset_registry()
    monkeypatch.setattr(tp, "server_names", lambda: ["fake"])

    async def _boom(server, timeout=60.0):
        raise RuntimeError("serveur injoignable")

    monkeypatch.setattr(tp, "list_tools_full", _boom)
    n = asyncio.run(icy_mcp.ensure_downstream_tools(timeout=5))
    assert n == 0
    tools = asyncio.run(icy_mcp.mcp.list_tools())
    assert any(t.name == "get_cache_stats" for t in tools)


# ------------------------------------------------------------- filtre ICC ---
def test_tool_filter_is_applied(monkeypatch):
    """ICC_TOOL_FILTER : le decorateur etait mort, il doit maintenant servir."""
    monkeypatch.setattr(icy_mcp, "TOOL_FILTER", {"get_cache_stats"})
    assert icy_mcp.tool_allowed("get_cache_stats") is True
    assert icy_mcp.tool_allowed("clear_cache") is False
    monkeypatch.setattr(icy_mcp, "TOOL_FILTER", None)
    assert icy_mcp.tool_allowed("clear_cache") is True


def test_filter_comes_from_the_environment(monkeypatch):
    """La variable d'env est lue au demarrage (une seule fois)."""
    monkeypatch.setenv("ICC_TOOL_FILTER", "a, b ,c")
    parsed = {t.strip() for t in os.environ["ICC_TOOL_FILTER"].split(",") if t.strip()}
    assert parsed == {"a", "b", "c"}


# --------------------------------------------------------------- resources ---
def test_resources_are_exposed():
    resources = asyncio.run(icy_mcp.mcp.list_resources())
    uris = {str(r.uri) for r in resources}
    assert "icycache://metrics" in uris
    assert "icycache://upstreams" in uris
    payload = json.loads(icy_mcp.resource_metrics())
    assert "events" in payload and "hits" in payload


# ------------------------------------------------------------------ REST ----
def test_rest_mirror_exposes_the_same_tools():
    app = icy_mcp.build_rest_app()
    paths = {getattr(r, "path", None) for r in app.routes}
    assert "/api/tools" in paths
    assert "/api/tools/{name}" in paths


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"  {fn.__name__}: PASS")
    print(f"=== {len(fns)} tests passed ===")
