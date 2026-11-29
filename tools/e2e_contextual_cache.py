#!/usr/bin/env python3
"""E2E local du cache CONTEXTUEL (L2) — preuve d'execution, sans reseau externe.

Demarre un faux upstream (compteur d'appels) + la VRAIE gateway (src/server.py)
sur une config temporaire, puis verifie le comportement du cache contextuel.

PHASE 1 (ctx_window = 2, mode "sûr" par defaut)
  A. 1re requete (historique A)                 -> MISS   (upstream appele)
  B. requete identique (historique A)           -> HIT exact
  C. MEME question, historique anterieur change -> HIT contextuel (upstream NON appele)
     La cle exacte rate ici (elle hash tout l'historique) : c'est exactement le
     cas mesure en production (256 entrees pour 89 questions).
  D. MEME question, RESULTAT D'OUTIL change     -> MISS   (pas de rejeu perime)

PHASE 2 (ctx_window = 0 : seule la trace des outils decide)
  E. meme question, contexte immediat different  -> HIT contextuel
  F. resultat d'outil change                     -> MISS   (la trace protege)

Base temporaire, ports libres, aucun appel externe. Ne touche pas db/cache.db.

    venv\\Scripts\\python.exe tools\\e2e_contextual_cache.py
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

# Imports au niveau module : avec `from __future__ import annotations`, FastAPI
# resout les annotations via les globals du module. Un import local ferait
# echouer la resolution de `Request` (422 "missing query param req").
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC = PROJECT_ROOT / "src"

sys.path.insert(0, str(SRC))


def free_ports(n: int) -> list:
    """n ports libres ET distincts (les sockets restent ouverts pendant la collecte)."""
    socks = []
    try:
        for _ in range(n):
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            socks.append(s)
        return [s.getsockname()[1] for s in socks]
    finally:
        for s in socks:
            s.close()


def wait_port(port: int, timeout: float = 30) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        with socket.socket() as s:
            s.settimeout(0.5)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.2)
    return False


def build_stub(port: int, state: dict):
    import uvicorn

    app = FastAPI()

    @app.post("/v1/chat/completions")
    async def chat(req: Request):
        body = await req.json()
        state["calls"] += 1
        state["bodies"].append(body)
        return JSONResponse({
            "id": "stub", "object": "chat.completion", "created": int(time.time()),
            "model": "stub-real",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "stub-ok"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 42, "completion_tokens": 7, "total_tokens": 49},
        })

    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(cfg)
    threading.Thread(target=server.run, daemon=True).start()
    return server


def agent_request(question: str, tool_output: str, early_extra: str = "",
                  late_extra: str = "") -> dict:
    """Requete type client agentique : appel d'outil + resultat + question.

    early_extra : message insere AVANT l'appel d'outil (hors fenetre de contexte)
    late_extra  : message insere juste AVANT la question (dans la fenetre)
    """
    msgs = [{"role": "system", "content": "Tu es Hermes, assistant technique."}]
    if early_extra:
        msgs.append({"role": "assistant", "content": early_extra})
    msgs += [
        {"role": "user", "content": "lis le fichier de config"},
        {"role": "assistant", "tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "read_file", "arguments": "{\"path\":\"config.json\"}"}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": tool_output},
    ]
    if late_extra:
        msgs.append({"role": "assistant", "content": late_extra})
    msgs.append({"role": "user", "content": question})
    return {"model": "stub-model", "messages": msgs, "temperature": 0}


def run_phase(label: str, ctx_window: int, checks_spec) -> bool:
    """Monte une gateway (config temporaire) et joue les scenarios donnes."""
    import httpx
    import uvicorn

    tmp = Path(tempfile.mkdtemp(prefix="icycache_e2e_"))
    db = tmp / "cache.db"
    cfg_path = tmp / "gateway.json"
    stub_port, gw_port = free_ports(2)

    cfg_path.write_text(json.dumps({
        "proxy": {"host": "127.0.0.1", "port": gw_port, "timeout": 30},
        "gateway": {"host": "127.0.0.1", "port": gw_port, "default_upstream": "stub"},
        "upstreams": {"stub": {"base_url": f"http://127.0.0.1:{stub_port}", "kind": "openai"}},
        "cache": {"db_path": str(db), "ttl_seconds": 3600, "max_entries": 100,
                  "cache_when_temperature_unset": True,
                  "contextual": {"enabled": True, "ctx_window": ctx_window}},
        "routing": {"enabled": False},
    }), encoding="utf-8")

    os.environ["ICYCACHE_CONFIG"] = str(cfg_path)
    os.environ["ICYCACHE_DB"] = str(db)
    os.environ.pop("PREFIX_INJECT_OPENAI_KEY", None)

    state = {"calls": 0, "bodies": []}
    build_stub(stub_port, state)
    if not wait_port(stub_port):
        print("[KO] faux upstream demarre")
        return False

    import server  # la VRAIE gateway

    gw_cfg = uvicorn.Config(server.app, host="127.0.0.1", port=gw_port, log_level="warning")
    gw = uvicorn.Server(gw_cfg)
    threading.Thread(target=gw.run, daemon=True).start()
    if not wait_port(gw_port):
        print("[KO] gateway demarree")
        return False

    url = f"http://127.0.0.1:{gw_port}/v1/chat/completions"

    def post(body):
        r = httpx.post(url, json=body, timeout=30)
        if r.status_code >= 400:
            print(f"    [debug] HTTP {r.status_code} : {r.text[:300]}")
        return r.headers.get("X-IcyCache-Hit-Type"), state["calls"]

    print(f"\n--- {label} (ctx_window={ctx_window}) ---")
    ok = True
    for name, body, expect_type, expect_delta in checks_spec:
        before = state["calls"]
        ht, calls = post(body)
        delta = calls - before
        if expect_type is None:
            passed = ht is None and delta == expect_delta
            shown = f"type={ht} appels+{delta}"
        else:
            passed = ht == expect_type and delta == expect_delta
            shown = f"type={ht} appels+{delta}"
        ok = ok and passed
        print(f"  [{'OK ' if passed else 'KO '}] {name}  ({shown})")
    return ok


def main() -> int:
    phase1 = [
        ("A. 1re requete -> MISS",
         agent_request("resume le skill", "CONTENU-V1"), None, 1),
        ("B. requete identique -> HIT exact",
         agent_request("resume le skill", "CONTENU-V1"), "exact", 0),
        ("C. meme question, historique anterieur change -> HIT contextuel",
         agent_request("resume le skill", "CONTENU-V1",
                       early_extra="Rappel : le projet utilise SQLite."), "contextual", 0),
        ("D. resultat d'outil change -> MISS (pas de rejeu perime)",
         agent_request("resume le skill", "CONTENU-V2-LE-FICHIER-A-CHANGE"), None, 1),
    ]

    phase2 = [
        ("E0. amorcage -> MISS",
         agent_request("resume le skill", "CONTENU-V1"), None, 1),
        ("E. meme question, contexte immediat different -> HIT contextuel",
         agent_request("resume le skill", "CONTENU-V1",
                       late_extra="J'ai deja lu le fichier."), "contextual", 0),
        ("F. resultat d'outil change -> MISS (la trace protege)",
         agent_request("resume le skill", "CONTENU-V2"), None, 1),
    ]

    # Chaque phase tourne dans un PROCESSUS DISTINCT : `import server` est
    # mis en cache dans le processus, donc deux gateways ne peuvent pas
    # cohabiter (config + base + ports differents).
    if "--phase" in sys.argv:
        idx = int(sys.argv[sys.argv.index("--phase") + 1])
        spec = phase1 if idx == 1 else phase2
        return 0 if run_phase(f"PHASE {idx}", 2 if idx == 1 else 0, spec) else 1

    import subprocess

    ok = True
    for idx in (1, 2):
        r = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--phase", str(idx)],
                           capture_output=True, text=True)
        print(r.stdout.rstrip())
        if r.returncode != 0:
            ok = False
            print(r.stderr[-800:])
    print("\n=== E2E cache contextuel ===")
    print(f"  verdict : {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
