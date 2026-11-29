#!/usr/bin/env python3
"""IcyCache - store de cache LLM (compatible avec la table `cache` de mcp_server.py).

La table `cache` existe deja en base (creee par mcp_server.py). Ce module y accede
sans la recreer ni l'alterer, a part une colonne additive `raw_hash` qui permet
de savoir si un hit vient d'un payload identique ou d'un payload normalise
equivalent (transparence pour le dashboard).

Format de stockage de `response` (v3) :
    {"_v": 3, "kind": "openai", "message": {...}, "usage": {...}, "model": "...",
     "finish_reason": "stop", "sse": "data: ...\\n\\n", "gen_time_ms": 123}

Les entrees v2 (mcp_server.py) restent lisibles.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import zlib
from pathlib import Path
from typing import Any, Dict, Optional

# Threshold above which responses are compressed (bytes). Use zlib (stdlib only).
_CCR_COMPRESS_THRESHOLD = int(os.environ.get("ICYCCR_COMPRESS_THRESHOLD", "8192"))

__all__ = ["CacheStore", "decode_entry", "encode_entry", "ccr_recover"]


def encode_entry(kind: str, message: Any, usage: Dict[str, Any], model: str,
                 finish_reason: str, sse: str, gen_time_ms: int) -> str:
    return json.dumps(
        {
            "_v": 3,
            "kind": kind,
            "message": message,
            "usage": usage or {},
            "model": model,
            "finish_reason": finish_reason or "stop",
            "sse": sse,
            "gen_time_ms": gen_time_ms,
        },
        ensure_ascii=False,
    )


def _ccr_compress(data: str) -> bytes:
    """Compress a string with zlib; returns raw bytes. No-op if already small."""
    if data and len(data.encode("utf-8")) > _CCR_COMPRESS_THRESHOLD:
        return zlib.compress(data.encode("utf-8"))
    return data.encode("utf-8")


def _ccr_decompress(data: bytes) -> str:
    """Decompress zlib-compressed bytes; returns string. No-op if not compressed."""
    if not data:
        return ""
    try:
        decoded = zlib.decompress(data)
        # If the decompressed content is small enough and originally wasn't compressed,
        # we might get back the raw bytes - handle gracefully
        if len(decoded) <= _CCR_COMPRESS_THRESHOLD and not data.startswith(b"x\x9c"):
            return decoded.decode("utf-8", errors="replace")
        return decoded.decode("utf-8", errors="replace")
    except (zlib.error, UnicodeDecodeError):
        # Fallback: return as-is decoded
        return data.decode("utf-8", errors="replace")


def decode_entry(raw: str) -> Dict[str, Any]:
    """Decode une entree cache (v3 ou v2 ou texte brut) en structure exploitable."""
    out: Dict[str, Any] = {"message": None, "usage": {}, "model": None, "finish_reason": "stop",
                           "sse": None, "gen_time_ms": None, "version": 0}
    if not raw:
        return out
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        out["message"] = {"role": "assistant", "content": raw}
        return out
    if not isinstance(data, dict):
        out["message"] = data
        return out
    v = data.get("_v")
    if v == 3:
        out.update({
            "message": data.get("message"),
            "usage": data.get("usage") or {},
            "model": data.get("model"),
            "finish_reason": data.get("finish_reason") or "stop",
            "sse": data.get("sse"),
            "gen_time_ms": data.get("gen_time_ms"),
            "version": 3,
        })
    elif v == 2:
        out.update({
            "message": data.get("message"),
            "usage": data.get("usage") or {},
            "model": data.get("model"),
            "finish_reason": data.get("finish_reason") or "stop",
            "sse": None,
            "gen_time_ms": data.get("gen_time_ms"),
            "version": 2,
        })
    else:
        out["message"] = data
        out["version"] = 1
    return out


class CacheStore:
    """Acces thread-safe (un lock par operation) au cache LLM."""

    def __init__(self, db_path: Path, ttl_seconds: int = 604800, max_entries: int = 10000):
        self.db_path = Path(db_path)
        self.ttl_seconds = int(ttl_seconds)
        self.max_entries = int(max_entries)
        self._lock = threading.Lock()
        # Compteur d'entrees maintenu (evite un COUNT(*) complet a chaque ecriture).
        self._count = None  # lazy: initialise au premier _migrate()
        # Timestamp du dernier janitor TTL (evite DELETE TTL sur toute la table a chaque write).
        self._last_janitor = 0.0
        # Intervalle mini (s) entre deux janitors TTL. Le TTL se resout donc par balayage
        # periodique, pas sur le write-path.
        self._janitor_interval = min(300.0, max(30.0, self.ttl_seconds / 100.0))
        self._migrate()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _migrate(self) -> None:
        """Schema minimal + colonnes additives uniquement (jamais de DROP / recreation).

        La table `cache` est historiquement creee par mcp_server.py ; on la cree
        ici si elle manque (base neuve, base temporaire de test) pour que le
        store soit autonome.
        """
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS cache ("
                    "prompt_hash TEXT PRIMARY KEY, normalized_prompt TEXT, original_prompt TEXT, "
                    "response TEXT, is_stream INTEGER, provider TEXT, model TEXT, "
                    "created_at TEXT DEFAULT CURRENT_TIMESTAMP, "
                    "last_accessed TEXT DEFAULT CURRENT_TIMESTAMP, access_count INTEGER DEFAULT 1)"
                )
                cols = {r[1] for r in conn.execute("PRAGMA table_info(cache)")}
                if "raw_hash" not in cols:
                    conn.execute("ALTER TABLE cache ADD COLUMN raw_hash TEXT")
                if "key_type" not in cols:
                    conn.execute("ALTER TABLE cache ADD COLUMN key_type TEXT")
                conn.commit()
                # Initialise le compteur maintenu une seule fois (au premier acces).
                if self._count is None:
                    self._count = conn.execute("SELECT COUNT(*) FROM cache").fetchone()[0]
            except sqlite3.OperationalError:
                pass
            finally:
                conn.close()

    def _janitor(self, conn: sqlite3.Connection) -> None:
        """Balayage TTL + eviction LRU, HORS du write-path chaud.

        Appele sous self._lock, au plus une fois par _janitor_interval (ou des que
        le compteur atteint max_entries). Remplace l'ancien DELETE TTL + COUNT(*)
        executes a CHAQUE set().
        """
        now = time.monotonic()
        # 1) purge TTL (bornee: ne s'execute que periodiquement)
        if now - self._last_janitor >= self._janitor_interval:
            cur = conn.execute(
                "DELETE FROM cache WHERE created_at < datetime('now', '-' || ? || ' seconds')",
                (self.ttl_seconds,),)
            if cur.rowcount and cur.rowcount > 0 and self._count is not None:
                self._count = max(0, self._count - cur.rowcount)
            self._last_janitor = now
        # 2) eviction LRU si depassement (compteur maintenu, pas de COUNT(*))
        if self._count is not None and self._count > self.max_entries:
            excess = self._count - self.max_entries
            conn.execute(
                "DELETE FROM cache WHERE prompt_hash IN "
                "(SELECT prompt_hash FROM cache ORDER BY last_accessed ASC LIMIT ?)", (excess,))
            self._count = self.max_entries

    def get(self, prompt_hash: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT normalized_prompt, original_prompt, response, is_stream, provider, model, "
                    "created_at, access_count, raw_hash, key_type FROM cache "
                    "WHERE prompt_hash = ? AND created_at >= datetime('now', '-' || ? || ' seconds')",
                    (prompt_hash, self.ttl_seconds),
                ).fetchone()
                if not row:
                    return None
                conn.execute(
                    "UPDATE cache SET access_count = access_count + 1, last_accessed = CURRENT_TIMESTAMP "
                    "WHERE prompt_hash = ?", (prompt_hash,))
                conn.commit()
                raw_response = row[2]
                # Decompress if it's compressed bytes (CCR)
                if isinstance(raw_response, bytes):
                    response_text = _ccr_decompress(raw_response)
                else:
                    response_text = raw_response
                return {
                    "prompt_hash": prompt_hash,
                    "normalized_prompt": row[0],
                    "original_prompt": row[1],
                    "response": response_text,
                    "is_stream": bool(row[3]),
                    "provider": row[4],
                    "model": row[5],
                    "created_at": row[6],
                    "access_count": (row[7] or 1) + 1,
                    "raw_hash": row[8],
                    "key_type": row[9] or "exact",
                }
            finally:
                conn.close()

    def set(self, prompt_hash: str, normalized: str, original: str, response: str,
            is_stream: bool, provider: str = None, model: str = None, raw_hash: str = None,
            key_type: str = "exact") -> None:
        with self._lock:
            conn = self._connect()
            try:
                # Compress response if above threshold (CCR optimization)
                response_bytes = _ccr_compress(response)
                response_to_store = response_bytes  # store as bytes blob

                conn.execute(
                    "INSERT OR REPLACE INTO cache "
                    "(prompt_hash, normalized_prompt, original_prompt, response, is_stream, provider, model, "
                    " created_at, last_accessed, access_count, raw_hash, key_type) "
                    "VALUES (?,?,?,?,?,?,?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1, ?, ?)",
                    (prompt_hash, normalized, original, response_to_store, int(bool(is_stream)), provider, model,
                     raw_hash, key_type),
                )
                if self._count is not None:
                    self._count += 1
                # Janitor hors write-path: TTL periodique + eviction LRU au seuil.
                self._janitor(conn)
                conn.commit()
            finally:
                conn.close()

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                total = conn.execute("SELECT COUNT(*) FROM cache").fetchone()[0]
                hits = conn.execute("SELECT COALESCE(SUM(access_count - 1), 0) FROM cache").fetchone()[0] or 0
                by_provider = dict(conn.execute(
                    "SELECT provider, COUNT(*) FROM cache GROUP BY provider").fetchall())
                by_model = dict(conn.execute(
                    "SELECT model, COUNT(*) FROM cache GROUP BY model ORDER BY 2 DESC LIMIT 20").fetchall())
                return {
                    "total_entries": total,
                    "total_hits": hits,
                    "by_provider": by_provider,
                    "by_model": by_model,
                    "db_path": str(self.db_path),
                }
            finally:
                conn.close()

    def get_stats(self) -> Dict[str, Any]:
        """Alias historique de `stats()` (appelé par mcp_server.py)."""
        return self.stats()

    def clear(self, prompt_hash: Optional[str] = None) -> int:
        with self._lock:
            conn = self._connect()
            try:
                if prompt_hash:
                    n = conn.execute("DELETE FROM cache WHERE prompt_hash = ?", (prompt_hash,)).rowcount
                else:
                    n = conn.execute("DELETE FROM cache").rowcount
                conn.commit()
                if self._count is not None:
                    self._count = max(0, self._count - n)
                return n
            finally:
                conn.close()

    def search(self, query: str, limit: int = 10) -> list:
        limit = max(1, min(int(limit), 200))
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT prompt_hash, normalized_prompt, provider, model, created_at, access_count "
                    "FROM cache WHERE normalized_prompt LIKE ? ORDER BY access_count DESC LIMIT ?",
                    ("%" + query + "%", limit)).fetchall()
                return [
                    {"hash": r[0][:8] + "...", "normalized": r[1], "provider": r[2],
                     "model": r[3], "created_at": r[4], "access_count": r[5]}
                    for r in rows
                ]
            finally:
                conn.close()


def ccr_recover(db_path: str | Path, hash_or_id: str) -> Optional[Dict[str, Any]]:
    """Recovery tool: given a hash/id, look up the cached entry and decompress the response.

    Returns the decoded entry dict (same shape as CacheStore.get()) or None if not found.
    Designed to be callable as `hermes icc cache recover <hash>` or imported:
        from icy_cache_store import ccr_recover
        result = ccr_recover("db/cache.db", some_hash)
    """
    from icy_cache_store import CacheStore
    store = CacheStore(Path(db_path))
    return store.get(hash_or_id)


__all__ = ["CacheStore", "decode_entry", "encode_entry", "ccr_recover"]
