#!/usr/bin/env python3
"""IcyCache upstream helpers.

Extraits de prefix_proxy.py SANS effets de bord a l'import (pas de logging.basicConfig,
pas d'init DB, pas de client httpx). Ne stocke aucune cle API.
"""
import os
import json
import hashlib


def _flag(name, default="1"):
    return os.environ.get(name, default) == "1"


INJECT_ANTHROPIC = _flag("PREFIX_INJECT_ANTHROPIC")      # ajoute cache_control racine
INJECT_OPENAI_KEY = _flag("PREFIX_INJECT_OPENAI_KEY")    # ajoute prompt_cache_key (upstream "openai" seulement)

# Modes de cache de prefixe supportes par upstream.
PREFIX_MODES = ("off", "prompt_cache_key", "cache_control")

# Anthropic : maximum 4 breakpoints de cache_control par requete.
# Au-dela, la requete est rejetee. L'ancienne implementation posait un
# cache_control sur CHAQUE tool (Hermes en envoie des dizaines) : prefix cache
# mort + 400 cote provider.
ANTHROPIC_MAX_BREAKPOINTS = 4

# Headers client transmis tels quels a l'upstream (aucune cle stockee cote IcyCache).
FWD_HEADERS = {"authorization", "x-api-key", "anthropic-version", "anthropic-beta", "content-type",
               "openai-organization", "openai-project", "http-referer", "x-title", "user-agent"}


def usage_from(kind, u):
    """Normalise le champ usage upstream. Valeurs absentes = None (jamais estimees)."""
    u = u or {}
    if kind == "anthropic":
        i = u.get("input_tokens")
        r = u.get("cache_read_input_tokens") or 0
        w = u.get("cache_creation_input_tokens") or 0
        total_in = (i or 0) + r + w if (i is not None or r or w) else None
        return {"prompt_tokens": total_in, "completion_tokens": u.get("output_tokens"),
                "cached_tokens": r, "cache_write_tokens": w}
    d = u.get("prompt_tokens_details") or {}
    return {"prompt_tokens": u.get("prompt_tokens"), "completion_tokens": u.get("completion_tokens"),
            "cached_tokens": d.get("cached_tokens") or 0, "cache_write_tokens": d.get("cache_write_tokens") or 0}


def _inject_anthropic_cache_control(body, history_breakpoint: bool = False) -> bool:
    """Pose `cache_control` sur les blocs stables, DANS LA LIMITE des 4 breakpoints.

    - 1 breakpoint sur le DERNIER outil : Anthropic met en cache TOUS les
      schemas d'outils (le prefixe = liste complete des outils).
    - 1 breakpoint sur le system prompt.
    - 1 breakpoint optionnel sur le dernier message user (cache conversationnel
      incrementiel, multi-tour). Desactive par defaut : une compaction de
      l'historique reecrit ce bloc.

    `cache_control` racine est INTERDIT (400 extra inputs) : uniquement des
    blocs de contenu.
    """
    used = 0

    tools = body.get("tools") or []
    if tools and isinstance(tools[-1], dict) and "cache_control" not in tools[-1]:
        tools[-1]["cache_control"] = {"type": "ephemeral"}
        used += 1

    system = body.get("system")
    if isinstance(system, str) and system.strip():
        body["system"] = [{"type": "text", "text": system,
                           "cache_control": {"type": "ephemeral"}}]
        used += 1
    elif isinstance(system, list) and system and used < ANTHROPIC_MAX_BREAKPOINTS:
        last = system[-1]
        if isinstance(last, dict) and "cache_control" not in last:
            last["cache_control"] = {"type": "ephemeral"}
            used += 1

    if history_breakpoint and used < ANTHROPIC_MAX_BREAKPOINTS:
        msgs = body.get("messages") or []
        if msgs and isinstance(msgs[-1], dict):
            last = msgs[-1]
            content = last.get("content")
            if isinstance(content, str) and content:
                last["content"] = [{"type": "text", "text": content,
                                    "cache_control": {"type": "ephemeral"}}]
                used += 1
            elif isinstance(content, list) and content and isinstance(content[-1], dict) \
                    and "cache_control" not in content[-1]:
                content[-1]["cache_control"] = {"type": "ephemeral"}
                used += 1

    return used > 0


def _extract_text(msg):
    """Extrait le texte d'un message : content str ou liste de blocs (multimodal)."""
    c = msg.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(b.get("text", "") for b in c if isinstance(b, dict) and "text" in b)
    return ""


def _mode_from_env(kind: str) -> str:
    """Mode par defaut derive des variables d'env (retro-compatible)."""
    if kind == "anthropic":
        return "cache_control" if INJECT_ANTHROPIC else "off"
    return "prompt_cache_key" if INJECT_OPENAI_KEY else "off"


def resolve_prefix_mode(name: str, upstream_cfg: dict, kind: str, policy: dict = None) -> str:
    """Mode de cache de prefixe pour un upstream donne.

    Precedence :
      1. `upstreams.<nom>.prefix_cache`   (config par upstream)
      2. `prefix_cache.modes.<nom>`        (table globale)
      3. `prefix_cache.default_mode`       (defaut global)
      4. variables d'env PREFIX_INJECT_ANTHROPIC / PREFIX_INJECT_OPENAI_KEY

    Pourquoi une granularite par upstream : `prompt_cache_key` est rejete
    (400 "Unsupported parameter(s): prompt_cache_key") par les wrappers
    OpenAI-compatibles stricts comme NVIDIA NIM. L'activation globale
    (PREFIX_INJECT_OPENAI_KEY=1) cassait donc tout le trafic NVIDIA ; l'activation
    par upstream active le prefix cache la ou le provider l'accepte.
    """
    per = (upstream_cfg or {}).get("prefix_cache")
    if isinstance(per, dict):
        per = per.get("mode")
    if isinstance(per, str) and per in PREFIX_MODES:
        return per
    pol = policy or {}
    modes = pol.get("modes") or {}
    val = modes.get(name) if isinstance(modes, dict) else None
    if isinstance(val, str) and val in PREFIX_MODES:
        return val
    default = pol.get("default_mode")
    if isinstance(default, str) and default in PREFIX_MODES:
        return default
    return _mode_from_env(kind)


def _prefix_digest(body) -> str:
    """Empreinte du PREFIXE provider : system + tools + 1er message user + modele.

    Le prefixe reellement facture par le provider est l'ordre
    system -> tools -> messages. Si les tools changent, le prefixe change :
    l'empreinte doit changer aussi (sinon deux prefixes distincts partagent
    la meme cle de cache provider).

    Le texte est pris BRUT (non normalise) : l'empreinte doit correspondre
    exactement aux tokens que le provider voit.
    """
    sys_parts = []
    sys_val = body.get("system")
    if isinstance(sys_val, str):
        sys_parts.append(sys_val)
    elif isinstance(sys_val, list):
        sys_parts.extend(b.get("text", "") for b in sys_val
                         if isinstance(b, dict) and isinstance(b.get("text"), str))
    msgs = [m for m in (body.get("messages") or []) if isinstance(m, dict)]
    for m in msgs:
        if m.get("role") in ("system", "developer"):
            sys_parts.append(_extract_text(m))
    first_user = next((_extract_text(m) for m in msgs if m.get("role") == "user"), "")
    tools_hash = hashlib.sha256(
        json.dumps(body.get("tools") or [], sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()[:16]
    src = json.dumps({"s": "\n".join(sys_parts), "t": tools_hash, "u": first_user,
                      "m": body.get("model") or ""}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(src.encode("utf-8")).hexdigest()[:16]


def mutate(kind, upstream, body, mode: str = None, history_breakpoint: bool = False):
    """Active le cache de prefixe cote fournisseur selon le mode de l'upstream.

    Retourne le nom du champ injecte (ou None).

    - `cache_control`    (Anthropic) : breakpoints sur system + dernier outil,
      dans la limite des 4 breakpoints autorises par l'API.
    - `prompt_cache_key` (OpenAI-compatible) : empreinte stable du prefixe,
      identique sur tous les tours d'une conversation -> les tours se collent
      au meme prefix cache (tokens d'entree factures ~10% au lieu de 100%).
    """
    if mode is None:
        mode = _mode_from_env(kind)

    if kind == "anthropic":
        if mode != "cache_control":
            return None
        if "cache_control" not in json.dumps(body):
            if _inject_anthropic_cache_control(body, history_breakpoint):
                return "cache_control"
        return None

    if mode != "prompt_cache_key":
        return None
    if "prompt_cache_key" in body:
        return None
    digest = _prefix_digest(body)
    body["prompt_cache_key"] = "ic-" + digest
    return "prompt_cache_key"



class StreamMeter:
    """Lit les evenements SSE au passage (sans les modifier) pour extraire usage + modele.

    `events` = nombre d'evenements data recus (compteur de CHUNKS, pas de tokens).
    """

    def __init__(self, kind):
        self.kind, self.buf, self.usage, self.model, self.events = kind, b"", {}, None, 0

    def feed(self, chunk):
        self.buf += chunk
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            raw = line[5:].strip()
            if raw == b"[DONE]":
                continue
            try:
                ev = json.loads(raw)
            except Exception:
                continue
            self.events += 1
            if self.kind == "anthropic":
                t = ev.get("type")
                if t == "message_start":
                    m = ev.get("message") or {}
                    self.model = m.get("model") or self.model
                    self.usage.update({k: v for k, v in (m.get("usage") or {}).items() if v is not None})
                elif t == "message_delta":
                    self.usage.update({k: v for k, v in (ev.get("usage") or {}).items() if v is not None})
            else:
                self.model = ev.get("model") or self.model
                if ev.get("usage"):
                    self.usage = ev["usage"]
