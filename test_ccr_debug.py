#!/usr/bin/env python3
import sys
sys.path.insert(0, r"D:/IcyCache/src")
from icy_cache_store import CacheStore, encode_entry, decode_entry, ccr_recover, _ccr_compress, _ccr_decompress
from pathlib import Path
import json
import sqlite3

# Test encode_entry
entry = encode_entry(
    kind="openai",
    message={"role": "assistant", "content": "x" * 20000},
    usage={"prompt_tokens": 10, "completion_tokens": 50, "total_tokens": 60},
    model="gpt-4",
    finish_reason="stop",
    sse="",
    gen_time_ms=123,
)

print("Entry type:", type(entry))
print("Entry length:", len(entry))

# Now let's see what decode_entry gives
decoded = decode_entry(entry)
print("Decoded message content length:", len(decoded.get("message", {}).get("content", "")) if decoded.get("message") else "N/A")

# Try storing and recovering
db_path = Path(r"D:/IcyCache/tests/test_ccr2.db")
if db_path.exists():
    db_path.unlink()

store = CacheStore(db_path, ttl_seconds=86400, max_entries=1000)
h = "test_hash_debug"
store.set(h, h, h, entry, is_stream=False, provider="test", model="test")

recovered = ccr_recover(db_path, h)
if recovered:
    rcontent = recovered.get("response", "")
    print("Recovered content length:", len(rcontent))
    print("Expected:", 20000)
    # Check if it's truncated
    if rcontent.startswith("x" * 20000):
        print("CONTENT STARTS WITH 20000 x's - OK")
    else:
        print("First 200 chars:", rcontent[:200])
        print("Last 200 chars:", rcontent[-200:])
else:
    print("Recovered is None")

conn = sqlite3.connect(db_path)
row = conn.execute("SELECT response FROM cache WHERE prompt_hash=?", (h,)).fetchone()
if row:
    stored = row[0]
    print("Stored type:", type(stored))
    if isinstance(stored, bytes):
        print("Stored as bytes, decompressed length:", len(_ccr_decompress(stored)))
    else:
        print("Stored as string, length:", len(stored))
conn.close()

db_path.unlink(missing_ok=True)
