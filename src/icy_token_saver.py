"""Token savers for IcyCache: tool compression, context trimming, prompt dedup.

Applied BEFORE cache key generation so compressed form is cached consistently.
Deterministic: same input always produces same output (cache-safe).

Token savings (estimated):
- Tool compression: 40-60% reduction on tools payload (biggest win for Hermes)
- Context trimming: removes old messages when conversation > threshold
- Prompt dedup: removes repeated whitespace/lines
"""

import json
import re
import logging

logger = logging.getLogger("icycache.token_saver")

# Config defaults
_DEFAULTS = {
    "enabled": True,
    "compress_tools": True,
    "max_tool_desc_len": 150,       # truncate description to first sentence or this many chars
    "strip_param_defaults": True,   # remove "default" from parameter schemas
    "strip_param_examples": True,    # remove "examples" from parameter schemas
    "strip_schema_metadata": True,  # remove $schema, $defs, additionalProperties
    "trim_context": True,
    "max_messages": 60,             # keep last N non-system messages
    "dedup_whitespace": True,
}


def compress_tools(tools: list, cfg: dict = None) -> list:
    """Compress tool descriptions to save input tokens.

    - Truncate verbose descriptions to first sentence (or max_tool_desc_len chars)
    - Strip $schema, $defs, examples, defaults, additionalProperties from parameter schemas
    - Compact long enum lists

    Deterministic: same tools input → same compressed output.
    """
    if not tools or not isinstance(tools, list):
        return tools

    c = {**_DEFAULTS, **(cfg or {})}
    max_desc = c.get("max_tool_desc_len", 150)

    compressed = []
    for tool in tools:
        if not isinstance(tool, dict):
            compressed.append(tool)
            continue

        t = json.loads(json.dumps(tool))  # deep copy (don't mutate original)
        fn = t.get("function", {})

        # Truncate description to first sentence
        desc = fn.get("description", "")
        if desc and len(desc) > max_desc:
            # Try first sentence
            parts = desc.split(". ")
            first = parts[0]
            if len(first) > max_desc:
                first = first[:max_desc - 3] + "..."
            fn["description"] = first + ("." if not first.endswith(".") else "")

        # Clean parameter schema
        params = fn.get("parameters", {})
        if isinstance(params, dict):
            # Strip metadata keys
            if c.get("strip_schema_metadata", True):
                for key in ("$schema", "$defs", "additionalProperties", "definitions"):
                    params.pop(key, None)

            # Compress property schemas
            props = params.get("properties", {})
            if isinstance(props, dict):
                for prop_name, prop_schema in props.items():
                    if not isinstance(prop_schema, dict):
                        continue
                    # Strip defaults and examples
                    if c.get("strip_param_defaults", True):
                        prop_schema.pop("default", None)
                    if c.get("strip_param_examples", True):
                        prop_schema.pop("examples", None)
                    prop_schema.pop("$comment", None)
                    # Truncate property descriptions
                    p_desc = prop_schema.get("description", "")
                    if p_desc and len(p_desc) > 80:
                        prop_schema["description"] = p_desc[:77] + "..."
                    # Compact long enum lists
                    enum = prop_schema.get("enum")
                    if isinstance(enum, list) and len(enum) > 8:
                        prop_schema["enum"] = enum[:8]
                        prop_schema["_enum_more"] = len(enum) - 8

        compressed.append(t)

    return compressed


def trim_context(messages: list, cfg: dict = None) -> list:
    """Trim conversation to last N messages, preserving all system messages.

    Deterministic: same messages → same trimmed output.
    """
    if not messages or not isinstance(messages, list):
        return messages

    c = {**_DEFAULTS, **(cfg or {})}
    max_msgs = c.get("max_messages", 60)

    if len(messages) <= max_msgs:
        return messages

    system_msgs = []
    other_msgs = []
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") == "system":
            system_msgs.append(msg)
        else:
            other_msgs.append(msg)

    # Keep all system + last N non-system messages
    trimmed = other_msgs[-max_msgs:]
    if system_msgs:
        # Insert system messages at the start
        return system_msgs + trimmed
    return trimmed


def dedup_whitespace(text: str) -> str:
    """Collapse excessive whitespace in text content.

    Deterministic: same text → same output.
    """
    if not text or not isinstance(text, str):
        return text

    # Collapse 3+ newlines to 2
    text = re.sub(r'\n{3,}', '\n\n', text)
    # Collapse 2+ spaces (not in code blocks)
    # Simple heuristic: only collapse when not between backticks
    lines = text.split('\n')
    in_code = False
    cleaned = []
    for line in lines:
        if '```' in line:
            in_code = not in_code
            cleaned.append(line)
            continue
        if not in_code:
            line = re.sub(r' {2,}', ' ', line)
        cleaned.append(line.rstrip())

    # Remove consecutive duplicate lines
    deduped = []
    for line in cleaned:
        if not deduped or deduped[-1] != line:
            deduped.append(line)

    return '\n'.join(deduped)


def apply_token_savers(body: dict, cfg: dict = None) -> tuple:
    """Apply all token savers to the request body.

    Returns (modified_body, stats) where stats has estimated savings.

    The modified_body is a NEW dict (original is not mutated).
    Token savers are applied BEFORE cache key generation for consistency.
    """
    if not isinstance(body, dict):
        return body, {"applied": False}

    c = {**_DEFAULTS, **(cfg or {})}
    if not c.get("enabled", True):
        return body, {"applied": False}

    # Deep copy to avoid mutating original
    out = json.loads(json.dumps(body))
    stats = {"applied": True, "tools_saved_bytes": 0, "messages_trimmed": 0, "text_saved_bytes": 0}

    # 1. Compress tools
    if c.get("compress_tools", True):
        tools = out.get("tools")
        if tools and isinstance(tools, list):
            original_size = len(json.dumps(tools, ensure_ascii=False))
            compressed = compress_tools(tools, c)
            new_size = len(json.dumps(compressed, ensure_ascii=False))
            out["tools"] = compressed
            stats["tools_saved_bytes"] = original_size - new_size
            stats["tools_count"] = len(tools)
            stats["tools_original_bytes"] = original_size
            stats["tools_compressed_bytes"] = new_size

    # 2. Trim context
    if c.get("trim_context", True):
        messages = out.get("messages")
        if messages and isinstance(messages, list) and len(messages) > c.get("max_messages", 60):
            original_count = len(messages)
            out["messages"] = trim_context(messages, c)
            stats["messages_trimmed"] = original_count - len(out["messages"])
            stats["messages_original_count"] = original_count
            stats["messages_final_count"] = len(out["messages"])

    # 3. Dedup whitespace in message content
    if c.get("dedup_whitespace", True):
        messages = out.get("messages", [])
        text_saved = 0
        for msg in messages:
            if isinstance(msg, dict):
                content = msg.get("content")
                if isinstance(content, str):
                    original_len = len(content)
                    msg["content"] = dedup_whitespace(content)
                    text_saved += original_len - len(msg["content"])
        stats["text_saved_bytes"] = text_saved

    stats["total_saved_bytes"] = (
        stats.get("tools_saved_bytes", 0) +
        stats.get("text_saved_bytes", 0)
    )

    return out, stats
