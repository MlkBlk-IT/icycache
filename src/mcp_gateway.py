#!/usr/bin/env python3
"""IcyCache - facade MCP de la gateway (LANCER).

DELTA-006 : le serveur MCP canonique vit dans `src/icy_mcp.py` (instance
FastMCP unique, contrat unique, miroir REST genere depuis la meme table de
tools). Ce fichier ne fait plus que demarrer le transport demande.

Avant, ce module definissait son PROPRE instance FastMCP avec 11 tools dont 7
dupliques de `mcp_server.py` : deux contrats pour le meme agent, et une
surface que le tray ne lancait jamais.

Surfaces conservees :
  MCP   : stdio | sse | streamable-http
  REST  : /api/tools, /api/tools/{nom}, /api/agent/events, /api/loop/check,
          /api/toolcache/{stats,flush,clear}, /api/realtime, /health
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SRC_DIR))


def _mcp_port() -> str:
    """Port du transport SSE de ce lanceur (8083 par defaut, sinon 'mcp' de la config)."""
    if "--mode" in sys.argv:
        i = sys.argv.index("--mode")
        if i + 1 < len(sys.argv) and sys.argv[i + 1] == "mcp-sse":
            import json
            cfg_path = Path(os.environ.get("ICYCACHE_CONFIG")
                            or (SRC_DIR.parent / "config" / "icycache.gateway.json"))
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                return str((cfg.get("mcp_gateway") or {}).get("port", 8083))
            except Exception:
                return "8083"
    return ""


os.environ.setdefault("ICC_MCP_PORT", _mcp_port())

from icy_mcp import app, mcp  # noqa: E402,F401


def main() -> int:
    import argparse
    import logging

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s - IcyCache.mcp - %(levelname)s - %(message)s")
    parser = argparse.ArgumentParser(description="IcyCache Gateway MCP")
    parser.add_argument("--mode", choices=["api", "mcp-stdio", "mcp-sse", "mcp-http", "all"],
                        default="api")
    parser.add_argument("--port", type=int, default=8082)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    if args.mode == "mcp-stdio":
        mcp.run(transport="stdio")
    elif args.mode == "mcp-sse":
        mcp.run(transport="sse")
    elif args.mode == "mcp-http":
        mcp.run(transport="streamable-http")
    elif args.mode == "all":
        import threading
        import uvicorn
        t = threading.Thread(target=uvicorn.run, args=(app,), kwargs={"host": args.host,
                             "port": args.port, "log_level": "warning"}, daemon=True)
        t.start()
        mcp.run(transport="sse")
    else:
        print(f"IcyCache MCP API  ->  http://{args.host}:{args.port}")
        import uvicorn
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
