#!/usr/bin/env python3
"""Sonde du support `prompt_cache_key` par upstream (LECTURE SEULE sur la config).

POURQUOI
--------
Le prefix cache est le VRAI cache d'un gateway agentique : le prefixe stable
(system + tools + debut de conversation) est facture ~0,1x par les providers
qui le supportent. Mais `prompt_cache_key` est REJETE (400) par les wrappers
OpenAI-compatibles stricts : NVIDIA NIM renvoie
`Validation: Unsupported parameter(s): prompt_cache_key`.

C'est pour cela que l'activation etait globale (PREFIX_INJECT_OPENAI_KEY=0) :
un interrupteur unique ne pouvait pas satisfaire les deux. IcyCache applique
maintenant une politique PAR UPSTREAM. Cette sonde etablit la verite par
EXECUTION au lieu de deviner.

USAGE (l'utilisateur le lance : le script appelle des APIs externes)
    venv\\Scripts\\python.exe tools\\probe_prefix_cache.py
    venv\\Scripts\\python.exe tools\\probe_prefix_cache.py --upstreams nvidia,groq
    venv\\Scripts\\python.exe tools\\probe_prefix_cache.py --model hermes-free --timeout 45

CLE API
-------
Priorite :
  1. upstreams.<nom>.api_key_env de la config gateway (si presente)
  2. variable d'env ICYCACHE_PROBE_KEY_<NOM> en majuscules (ex. ICYCACHE_PROBE_KEY_NVIDIA)
  3. variable d'env ICYCACHE_PROBE_KEY (generique)
Sans cle : l'upstream est ignore (le script ne devine pas de secret).

SORTIE
------
Tableau de verdict + extrait de configuration a coller dans
config/icycache.gateway.json -> section "prefix_cache" -> "modes".
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG = PROJECT_ROOT / "config" / "icycache.gateway.json"


def load_upstreams() -> dict:
    try:
        data = json.loads(CONFIG.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[!] config illisible: {CONFIG} ({exc})")
        return {}
    return data.get("upstreams") or {}


def api_key_for(name: str, cfg: dict) -> str:
    env_name = (cfg.get("api_key_env") or "").strip()
    if env_name and os.environ.get(env_name):
        return os.environ[env_name]
    for var in (f"ICYCACHE_PROBE_KEY_{name.upper().replace('-', '_')}", "ICYCACHE_PROBE_KEY"):
        if os.environ.get(var):
            return os.environ[var]
    return ""


def call(base_url: str, key: str, model: str, with_cache_key: bool, timeout: float):
    """-> (status_code, message_erreur)."""
    url = base_url.rstrip("/")
    if not url.endswith("/v1") and "/v1/" not in url:
        url += "/v1"
    url += "/chat/completions"
    body = {"model": model, "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1, "temperature": 0}
    if with_cache_key:
        body["prompt_cache_key"] = "ic-probe-0001"
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        r = httpx.post(url, json=body, headers=headers, timeout=timeout)
    except httpx.HTTPError as exc:
        return 0, str(exc)[:120]
    if r.status_code >= 400:
        return r.status_code, r.text[:200]
    return r.status_code, ""


def probe(name: str, cfg: dict, model: str, timeout: float) -> dict:
    key = api_key_for(name, cfg)
    if not key:
        return {"upstream": name, "verdict": "SANS CLE", "mode": "off", "detail": ""}
    base = str(cfg.get("base_url") or "")
    if not base:
        return {"upstream": name, "verdict": "SANS BASE_URL", "mode": "off", "detail": ""}

    st_a, err_a = call(base, key, model, False, timeout)
    st_b, err_b = call(base, key, model, True, timeout)

    detail = ""
    if st_b == 0:
        verdict, mode = "RESEAU", "off"
        detail = err_b
    elif st_b >= 400 and "prompt_cache_key" in err_b:
        verdict, mode = "REJETTE (400)", "off"
        detail = err_b[:120]
    elif st_b >= 400 and st_a >= 400:
        verdict, mode = "ERREUR COMMUNE", "off"
        detail = (err_a or err_b)[:120]
    elif st_b >= 400:
        verdict, mode = "REJETTE", "off"
        detail = err_b[:120]
    elif st_a >= 400 and st_b < 400:
        verdict, mode = "ACCEPTE", "prompt_cache_key"
    else:
        # Les deux reussissent : le champ est accepte (ou ignore). Concretement
        # : soit le prefix cache est actif, soit il est neutre.
        verdict, mode = "ACCEPTE", "prompt_cache_key"
    if verdict == "ACCEPTE":
        detail = f"sans={st_a} avec={st_b}"
    return {"upstream": name, "verdict": verdict, "mode": mode, "detail": detail}


def main() -> int:
    ap = argparse.ArgumentParser(description="Sonde le support prompt_cache_key par upstream")
    ap.add_argument("--upstreams", default="", help="liste comma-separee (defaut: tous)")
    ap.add_argument("--model", default="hermes-free", help="modele de test")
    ap.add_argument("--timeout", type=float, default=30.0)
    args = ap.parse_args()

    upstreams = load_upstreams()
    if not upstreams:
        print("[!] aucun upstream dans la config")
        return 1

    wanted = [u.strip() for u in args.upstreams.split(",") if u.strip()] or sorted(upstreams)

    print(f"config    : {CONFIG}")
    print(f"modele    : {args.model}")
    print(f"upstreams : {', '.join(wanted)}\n")
    print(f"{'upstream':<14} {'verdict':<18} {'mode':<18} detail")
    print("-" * 92)

    results = []
    for name in wanted:
        cfg = upstreams.get(name)
        if not cfg:
            print(f"{name:<14} {'INCONNU':<18}")
            continue
        r = probe(name, cfg, args.model, args.timeout)
        results.append(r)
        print(f"{r['upstream']:<14} {r['verdict']:<18} {r['mode']:<18} {r['detail']}")

    accepted = [r["upstream"] for r in results if r["mode"] == "prompt_cache_key"]
    print("\n--- extrait de configuration a coller dans config/icycache.gateway.json ---")
    print('  "prefix_cache": {')
    print('    "default_mode": "off",')
    print('    "history_breakpoint": false,')
    print('    "modes": {')
    for name in accepted:
        print(f'      "{name}": "prompt_cache_key",')
    print('      "anthropic": "cache_control"')
    print('    }')
    print('  }')
    if not accepted:
        print("\n[!] Aucun upstream n'a accepte prompt_cache_key : le prefix cache reste desactive.")
        print("    (Verifier les cles API : un 401/403 se lit 'ERREUR COMMUNE'.)")
    else:
        print("\n[i] Un 'ACCEPTE' ne prouve pas que le prefix cache EST actif chez le provider")
        print("    (certains ignorent le champ). Preuve : 'cached_tokens' non nul dans /api/metrics.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
