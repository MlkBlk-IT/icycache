"""DELTA-005 : politique de cache de PREFIXE par upstream.

Deux corrections verifiees par la documentation :
  - Anthropic accepte au maximum 4 breakpoints `cache_control`. L'ancienne
    implementation en posait un sur CHAQUE tool (Hermes en envoie des
    dizaines) -> prefix cache mort + 400.
  - `prompt_cache_key` est rejete (400 "Unsupported parameter(s)") par les
    wrappers OpenAI-compatibles stricts (NVIDIA NIM). L'activation ne peut
    donc plus etre globale : elle est par upstream.

Ces tests n'importent PAS `server` (independance de l'ordre de collecte).
"""
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC = PROJECT_ROOT / "src"
sys.path.insert(0, str(SRC))

import upstream_utils  # noqa: E402


# ------------------------------------------------------------ precedence ----
def test_per_upstream_config_wins():
    policy = {"default_mode": "off", "modes": {"groq": "prompt_cache_key"}}
    cfg = {"prefix_cache": "prompt_cache_key"}
    assert upstream_utils.resolve_prefix_mode("groq", cfg, "openai", policy) == "prompt_cache_key"


def test_per_upstream_config_as_dict():
    policy = {"default_mode": "off"}
    cfg = {"prefix_cache": {"mode": "cache_control"}}
    assert upstream_utils.resolve_prefix_mode("x", cfg, "openai", policy) == "cache_control"


def test_global_modes_table():
    policy = {"default_mode": "off", "modes": {"groq": "prompt_cache_key"}}
    assert upstream_utils.resolve_prefix_mode("groq", {}, "openai", policy) == "prompt_cache_key"


def test_default_mode():
    policy = {"default_mode": "prompt_cache_key"}
    assert upstream_utils.resolve_prefix_mode("zzz", {}, "openai", policy) == "prompt_cache_key"


def test_off_is_explicit():
    policy = {"default_mode": "prompt_cache_key", "modes": {"nvidia": "off"}}
    assert upstream_utils.resolve_prefix_mode("nvidia", {}, "openai", policy) == "off"


def test_env_is_the_last_resort():
    """Sans config : le mode retombe sur les variables d'env."""
    old_key = os.environ.get("PREFIX_INJECT_OPENAI_KEY")
    old_anth = os.environ.get("PREFIX_INJECT_ANTHROPIC")
    try:
        os.environ["PREFIX_INJECT_OPENAI_KEY"] = "0"
        os.environ["PREFIX_INJECT_ANTHROPIC"] = "1"
        assert upstream_utils.resolve_prefix_mode("zzz", {}, "openai", {}) == "off"
        assert upstream_utils.resolve_prefix_mode("zzz", {}, "anthropic", {}) == "cache_control"
    finally:
        if old_key is None:
            os.environ.pop("PREFIX_INJECT_OPENAI_KEY", None)
        else:
            os.environ["PREFIX_INJECT_OPENAI_KEY"] = old_key
        if old_anth is None:
            os.environ.pop("PREFIX_INJECT_ANTHROPIC", None)
        else:
            os.environ["PREFIX_INJECT_ANTHROPIC"] = old_anth


# --------------------------------------------------------- anthropic -------
def _tools(n):
    return [{"type": "function", "function": {"name": f"t{i}", "description": "x" * 200}}
            for i in range(n)]


def test_anthropic_respects_the_4_breakpoints_limit():
    body = {"model": "m", "system": "systeme", "messages": [{"role": "user", "content": "hi"}],
            "tools": _tools(40)}
    upstream_utils.mutate("anthropic", "anthropic", body, mode="cache_control")
    n = sum(1 for t in body["tools"] if "cache_control" in t)
    assert n == 1, "un seul breakpoint sur les outils (le DERNIER)"
    assert "cache_control" in body["tools"][-1]
    assert "cache_control" not in body["tools"][0]
    assert isinstance(body["system"], list) and "cache_control" in body["system"][0]


def test_anthropic_history_breakpoint_is_opt_in():
    body = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
    upstream_utils.mutate("anthropic", "anthropic", body, mode="cache_control",
                          history_breakpoint=True)
    content = body["messages"][0]["content"]
    assert isinstance(content, list) and "cache_control" in content[0]


def test_anthropic_no_breakpoint_without_mode():
    body = {"model": "m", "system": "systeme", "messages": [{"role": "user", "content": "hi"}],
            "tools": _tools(3)}
    assert upstream_utils.mutate("anthropic", "anthropic", body, mode="off") is None
    assert not any("cache_control" in t for t in body["tools"])


# ------------------------------------------------------------- openai -------
def _body(tools=None, model="m", first_user="premiere question"):
    body = {"model": model, "messages": [
        {"role": "system", "content": "systeme"},
        {"role": "user", "content": first_user},
        {"role": "assistant", "content": "reponse"},
        {"role": "user", "content": "question suivante"},
    ]}
    if tools is not None:
        body["tools"] = tools
    return body


def test_prompt_cache_key_injected_when_mode_allows():
    body = _body()
    assert upstream_utils.mutate("openai", "openai", body, mode="prompt_cache_key") == "prompt_cache_key"
    assert body["prompt_cache_key"].startswith("ic-")


def test_no_prompt_cache_key_when_mode_off():
    body = _body()
    assert upstream_utils.mutate("openai", "nvidia", body, mode="off") is None
    assert "prompt_cache_key" not in body


def test_prompt_cache_key_is_stable_across_turns():
    """Les tours d'une conversation doivent coller au meme prefixe cache."""
    a = _body()
    b = _body()
    b["messages"][3]["content"] = "une autre question"
    upstream_utils.mutate("openai", "openai", a, mode="prompt_cache_key")
    upstream_utils.mutate("openai", "openai", b, mode="prompt_cache_key")
    assert a["prompt_cache_key"] == b["prompt_cache_key"]


def test_prompt_cache_key_changes_when_tools_change():
    """Les tools font partie du prefixe facture : le changer doit changer la cle."""
    a = _body(tools=[{"type": "function", "function": {"name": "f"}}])
    b = _body(tools=[{"type": "function", "function": {"name": "g"}}])
    upstream_utils.mutate("openai", "openai", a, mode="prompt_cache_key")
    upstream_utils.mutate("openai", "openai", b, mode="prompt_cache_key")
    assert a["prompt_cache_key"] != b["prompt_cache_key"]


def test_prompt_cache_key_changes_when_model_changes():
    a = _body(model="m1")
    b = _body(model="m2")
    upstream_utils.mutate("openai", "openai", a, mode="prompt_cache_key")
    upstream_utils.mutate("openai", "openai", b, mode="prompt_cache_key")
    assert a["prompt_cache_key"] != b["prompt_cache_key"]


def test_existing_prompt_cache_key_is_not_overwritten():
    body = _body()
    body["prompt_cache_key"] = "client-supplied"
    upstream_utils.mutate("openai", "openai", body, mode="prompt_cache_key")
    assert body["prompt_cache_key"] == "client-supplied"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"  {fn.__name__}: PASS")
    print(f"=== {len(fns)} tests passed ===")
