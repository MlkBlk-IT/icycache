#!/usr/bin/env python3
"""Mesure du hit rate IcyCache (LECTURE SEULE sur db/cache.db).

Trois chiffres :
  1. hit rate REEL     : HIT / (HIT + MISS + BYPASS), par type de hit ;
  2. plafond EXACT     : 1 - (hash distincts / requetes) -> le max atteignable
                          par un cache qui hash le corps complet (historique
                          compris) : c'est le plafond actuel du cache exact ;
  3. plafond CONTEXTUEL: 1 - (ctx_hash distincts / requetes) -> le max
                          atteignable par le cache contextuel (L2) sur le
                          trafic REEL : question + etat identiques.

Le (3) est la preuve que le hit rate peut monter : il se mesure sur le trafic
qui a deja passe, via la colonne `events.ctx_hash` (ajoutee en DELTA-005).

    venv\\Scripts\\python.exe tools\\measure_hit_rate.py
    venv\\Scripts\\python.exe tools\\measure_hit_rate.py --since 7
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = os.environ.get("ICYCACHE_DB") or str(PROJECT_ROOT / "db" / "cache.db")


def q(conn, sql, args=()):
    conn.row_factory = sqlite3.Row
    return [dict(r) for r in conn.execute(sql, args)]


def main() -> int:
    ap = argparse.ArgumentParser(description="Hit rate IcyCache (exact vs contextuel)")
    ap.add_argument("--since", type=int, default=0, help="fenetre en jours (0 = tout)")
    args = ap.parse_args()

    if not Path(DB_PATH).exists():
        print(f"[KO] base introuvable : {DB_PATH}")
        return 1

    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(events)")}
    has_ctx = "ctx_hash" in cols
    where, params = "", []
    if args.since:
        where = "WHERE ts >= datetime('now', ?)"
        params = [f"-{args.since} days"]

    tot = q(conn, f"SELECT COUNT(*) n FROM events {where}", params)[0]["n"]
    if not tot:
        print("[!] aucun evenement")
        return 1

    kinds = q(conn, f"SELECT kind, COUNT(*) n FROM events {where} GROUP BY 1 ORDER BY 2 DESC", params)
    hits_by_type = q(conn, f"SELECT COALESCE(hit_type,'(none)') t, COUNT(*) n FROM events "
                           f"{where + ' AND ' if where else 'WHERE '}kind='HIT' GROUP BY 1 ORDER BY 2 DESC",
                      params)
    hashes = q(conn, f"SELECT COUNT(DISTINCT hash) d, COUNT(*) n FROM events {where}", params)[0]
    ctx = {"d": 0, "n": 0}
    if has_ctx:
        ctx = q(conn, f"SELECT COUNT(DISTINCT ctx_hash) d, COUNT(*) n FROM events "
                      f"{where + ' AND ' if where else 'WHERE '}ctx_hash IS NOT NULL AND ctx_hash != ''",
                params)[0]

    n_hit = sum(k["n"] for k in kinds if k["kind"] == "HIT")
    n_miss = sum(k["n"] for k in kinds if k["kind"] == "MISS")
    n_bypass = sum(k["n"] for k in kinds if k["kind"] == "BYPASS")
    denom = n_hit + n_miss + n_bypass

    print("=" * 68)
    print(f"IcyCache - hit rate   base: {DB_PATH}")
    print("=" * 68)
    print(f"\nevenements analyses : {tot}")
    for k in kinds:
        print(f"  {k['kind']:<8} {k['n']:>8}")
    print(f"\nHIT / MISS / BYPASS : {n_hit} / {n_miss} / {n_bypass}")
    print(f"HIT RATE REEL        : {100.0 * n_hit / denom:.1f} %")

    print("\nrepartition des hits :")
    for h in hits_by_type:
        print(f"  {h['t']:<12} {h['n']:>8}  ({100.0 * h['n'] / max(1, n_hit):.1f} % des hits)")

    print("\nplafonds atteignables sur ce trafic :")
    if hashes["n"]:
        ceiling_exact = 100.0 * (1 - hashes["d"] / hashes["n"])
        print(f"  cache EXACT     : {ceiling_exact:5.1f} %  "
              f"({hashes['d']} cles exactes distinctes pour {hashes['n']} requetes)")
    if ctx["n"]:
        ceiling_ctx = 100.0 * (1 - ctx["d"] / ctx["n"])
        print(f"  cache CONTEXTUEL: {ceiling_ctx:5.1f} %  "
              f"({ctx['d']} etats distincts pour {ctx['n']} requetes)")
        gain = ceiling_ctx - (100.0 * (1 - hashes["d"] / hashes["n"]) if hashes["n"] else 0)
        print(f"  gain potentiel  : {gain:+5.1f} points de hit rate")
    else:
        print("  cache CONTEXTUEL: n/d (colonne ctx_hash absente : la base n'a pas encore")
        print("                    ete migree — elle le sera au prochain demarrage de la gateway)")
    print("\n[info] le plafond CONTEXTUEL suppose que l'etat (system, tools, trace des")
    print("       outils, fenetre) est identique entre deux requetes : le rejeu est")
    print("       alors sur, mais la reponse peut dependre de la conversation.")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
