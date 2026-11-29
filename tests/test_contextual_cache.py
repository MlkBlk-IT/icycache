"""DELTA-005 : cache CONTEXTUEL (L2) — la cle qui fait monter le hit rate.

Probleme mesure : 256 entrees de cache pour 89 questions reellement posees
(100 fois la meme question = 100 cles). La cle exacte hash le CORPS COMPLET
(system + tools + tout l'historique + tool_call_id) : sur un client agentique
l'historique change a chaque tour -> nouvelle cle -> 0 hit.

La cle contextuelle repond a "meme question dans le meme etat ?". L'etat =
system + tools + trace des outils + fenetre de contexte immediate. Si
l'environnement change (fichier modifie, autre commande), la trace change ->
aucune reponse perimee n'est rejouee.

Ces tests n'importent PAS `server` : ils travaillent sur les briques pures
(icy_normalize / icy_cache_store) pour ne pas dependre de l'ordre de collecte.
"""
import sqlite3
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC = PROJECT_ROOT / "src"
sys.path.insert(0, str(SRC))

import icy_normalize  # noqa: E402
from icy_cache_store import CacheStore, decode_entry, encode_entry  # noqa: E402

CTX = {"kind": "openai", "path": "/v1/chat/completions"}


def _body(msgs, system="Tu es un assistant.", tools=None, model="m"):
    body = {"model": model, "messages": msgs, "system": system}
    if tools is not None:
        body["tools"] = tools
    return body


def _agent_turn(question, tool_output="contenu du fichier", call_id="call_1"):
    """Historique type agent : appel d'outil + resultat + question."""
    return [
        {"role": "assistant", "tool_calls": [
            {"id": call_id, "function": {"name": "read_file", "arguments": '{"p":"a.txt"}'}}]},
        {"role": "tool", "tool_call_id": call_id, "content": tool_output},
        {"role": "user", "content": question},
    ]


# --------------------------------------------------------------- stabilite ---
def test_same_question_same_state_same_key():
    a = _body(_agent_turn("revise le skill"))
    b = _body(_agent_turn("revise le skill"))
    assert icy_normalize.cache_key_contextual(a, CTX) == icy_normalize.cache_key_contextual(b, CTX)


def test_same_question_different_tool_result_different_key():
    """L'environnement a change -> la reponse memorisee est perimee -> pas de rejeu."""
    a = _body(_agent_turn("revise le skill", tool_output="v1"))
    b = _body(_agent_turn("revise le skill", tool_output="v2"))
    assert icy_normalize.cache_key_contextual(a, CTX) != icy_normalize.cache_key_contextual(b, CTX)


def test_same_question_different_tool_call_different_key():
    a = _body([{"role": "assistant", "tool_calls": [
        {"id": "c1", "function": {"name": "grep", "arguments": '{"p":"x"}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "r"},
        {"role": "user", "content": "revise"}])
    b = _body([{"role": "assistant", "tool_calls": [
        {"id": "c2", "function": {"name": "grep", "arguments": '{"p":"y"}'}}]},
        {"role": "tool", "tool_call_id": "c2", "content": "r"},
        {"role": "user", "content": "revise"}])
    assert icy_normalize.cache_key_contextual(a, CTX) != icy_normalize.cache_key_contextual(b, CTX)


def test_tool_call_id_is_volatile_but_action_is_not():
    """Deux executions identiques de la meme commande = meme etat."""
    a = _body(_agent_turn("revise", call_id="call_a"))
    b = _body(_agent_turn("revise", call_id="call_b"))
    assert icy_normalize.cache_key_contextual(a, CTX) == icy_normalize.cache_key_contextual(b, CTX)


def test_different_question_different_key():
    a = _body(_agent_turn("revise le skill"))
    b = _body(_agent_turn("revise le curriculum"))
    assert icy_normalize.cache_key_contextual(a, CTX) != icy_normalize.cache_key_contextual(b, CTX)


def test_different_model_different_key():
    a = _body(_agent_turn("revise"), model="m1")
    b = _body(_agent_turn("revise"), model="m2")
    assert icy_normalize.cache_key_contextual(a, CTX) != icy_normalize.cache_key_contextual(b, CTX)


def test_different_system_different_key():
    a = _body(_agent_turn("revise"), system="Tu es un assistant.")
    b = _body(_agent_turn("revise"), system="Tu es un pirate.")
    assert icy_normalize.cache_key_contextual(a, CTX) != icy_normalize.cache_key_contextual(b, CTX)


def test_different_tools_different_key():
    a = _body(_agent_turn("revise"), tools=[{"type": "function", "function": {"name": "f"}}])
    b = _body(_agent_turn("revise"), tools=[{"type": "function", "function": {"name": "g"}}])
    assert icy_normalize.cache_key_contextual(a, CTX) != icy_normalize.cache_key_contextual(b, CTX)


def test_upstream_is_not_part_of_the_key():
    """Le router (mode auto) change de provider : le hit doit survivre."""
    body = _body(_agent_turn("revise"))
    k1 = icy_normalize.cache_key_contextual(body, {"kind": "openai", "path": "/v1/chat/completions",
                                                   "upstream": "nvidia"})
    k2 = icy_normalize.cache_key_contextual(body, {"kind": "openai", "path": "/v1/chat/completions",
                                                   "upstream": "omniroute"})
    assert k1 == k2


def test_contextual_key_is_namespaced():
    """L'espace contextuel ne peut pas collisionner avec l'espace exact."""
    body = _body(_agent_turn("revise"))
    ctx = icy_normalize.cache_key_contextual(body, CTX)
    exact = icy_normalize.cache_key(body, {"upstream": "nvidia", "path": "/v1/chat/completions"})
    assert ctx.startswith("ctx:")
    assert ctx != exact


def test_exact_key_differs_while_contextual_key_matches():
    """C'est LE point : meme question rejouee dans un historique different."""
    a = _body(_agent_turn("revise") + [{"role": "assistant", "content": "ok"}])
    b = _body(_agent_turn("revise"))
    assert icy_normalize.cache_key(a) != icy_normalize.cache_key(b)
    assert icy_normalize.cache_key_contextual(a, CTX) == icy_normalize.cache_key_contextual(b, CTX)


# ------------------------------------------------------------- fenetre K -----
def test_ctx_window_zero_keeps_tool_trace():
    """ctx_window=0 : la conversation est ignoree, l'ENVIRONNEMENT reste lie."""
    a = _body(_agent_turn("revise", tool_output="v1"))
    b = _body(_agent_turn("revise", tool_output="v2"))
    ka = icy_normalize.cache_key_contextual(a, CTX, ctx_window=0)
    kb = icy_normalize.cache_key_contextual(b, CTX, ctx_window=0)
    assert ka != kb, "la trace des outils doit rester dans l'empreinte"


def test_ctx_window_widens_the_key():
    body = _body([{"role": "user", "content": "premiere question"},
                  {"role": "assistant", "content": "reponse 1"},
                  {"role": "user", "content": "question finale"}])
    k0 = icy_normalize.cache_key_contextual(body, CTX, ctx_window=0)
    k2 = icy_normalize.cache_key_contextual(body, CTX, ctx_window=2)
    assert k0 != k2


def test_no_question_returns_none():
    body = {"model": "m", "messages": [{"role": "assistant", "content": "salut"}]}
    assert icy_normalize.cache_key_contextual(body, CTX) is None


def test_empty_question_returns_none():
    body = {"model": "m", "messages": [{"role": "user", "content": "   "}]}
    assert icy_normalize.cache_key_contextual(body, CTX) is None


# ------------------------------------------------------------------ store ---
def test_store_and_get_contextual_entry():
    tmp = Path(tempfile.mkdtemp(prefix="icycache_ctx_")) / "cache.db"
    store = CacheStore(tmp, ttl_seconds=60, max_entries=10)
    key = icy_normalize.cache_key_contextual(_body(_agent_turn("revise")), CTX)
    stored = encode_entry("openai", {"role": "assistant", "content": "ok"},
                          {"prompt_tokens": 10, "completion_tokens": 2}, "m", "stop", "", 5)
    store.set(key, "revise", "revise", stored, False, "nvidia", "m", "raw", key_type="contextual")
    hit = store.get(key)
    assert hit is not None
    assert hit["key_type"] == "contextual"
    assert decode_entry(hit["response"])["message"]["content"] == "ok"
    store.clear()


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"  {fn.__name__}: PASS")
    print(f"=== {len(fns)} tests passed ===")
