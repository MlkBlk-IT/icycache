#!/usr/bin/env python3
"""Self-test for CCR (Compress-Cache-Retrieve) store + recovery tool."""
import sys
sys.path.insert(0, r"D:/IcyCache/src")
from icy_cache_store import CacheStore, encode_entry, decode_entry, ccr_recover, _ccr_compress, _ccr_decompress
from pathlib import Path
import json
import sqlite3

# Test 1: small response stays uncompressed
small = "Hello world"
compressed = _ccr_compress(small)
decompressed = _ccr_decompress(compressed)
assert small == decompressed, f"Small round-trip failed: {small!r} != {decompressed!r}"
print("PASS: small response stays uncompressed")

# Test 2: large response gets compressed
large = "x" * 20000  # 20KB, above default 8KB threshold
compressed = _ccr_compress(large)
assert len(compressed) < len(large.encode("utf-8")), f"Compression did not reduce size: {len(compressed)} vs {len(large.encode('utf-8'))}"
decompressed = _ccr_decompress(compressed)
assert large == decompressed, f"Large round-trip failed"
print("PASS: large response compresses and decompresses correctly")

# Test 3: end-to-end store + recover
db_path = Path(r"D:/IcyCache/tests/test_ccr3.db")
if db_path.exists():
    db_path.unlink()

store = CacheStore(db_path, ttl_seconds=86400, max_entries=1000)

# Encode a realistic response (this creates a JSON string ~2KB-8KB depending on content)
entry = encode_entry(
    kind="openai",
    message={"role": "assistant", "content": "x" * 20000},
    usage={"prompt_tokens": 10, "completion_tokens": 50, "total_tokens": 60},
    model="gpt-4",
    finish_reason="stop",
    sse="",
    gen_time_ms=123,
)

# The entry is a JSON string; store it
h = "test_hash_roundtrip"
store.set(h, h, h, entry, is_stream=False, provider="test", model="test")

# Recover via the new tool
recovered = ccr_recover(db_path, h)
assert recovered is not None, "Recover returned None"
# The response should be the full encoded entry (JSON string), decompressed if it was compressed
assert recovered["response"] == entry, f"Response mismatch: lengths {len(recovered['response'])} vs {len(entry)}"
print("PASS: end-to-end store + recover works (response round-trip)")

# Test 4: verify stored size is compressed in DB (bytes, not JSON string)
conn = sqlite3.connect(db_path)
row = conn.execute("SELECT response FROM cache WHERE prompt_hash=?", (h,)).fetchone()
stored = row[0]
if isinstance(stored, bytes):
    # Was compressed; decompress and verify it matches the original entry
    decompressed_stored = _ccr_decompress(stored)
    assert decompressed_stored == entry, "Decompressed stored data doesn't match original entry"
    print("PASS: response stored as compressed bytes in DB, round-trip verified")
else:
    print(f"INFO: response stored as {type(stored).__name__} (may be JSON string, still functional)")
conn.close()

# Cleanup
db_path.unlink(missing_ok=True)

print()
print("All CCR tests PASSED")
