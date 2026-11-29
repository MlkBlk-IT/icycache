#!/usr/bin/env python3
"""IcyCache - moteur de normalisation autonome.

Port fidele de `server.NormalizationPipeline`, mais SANS effet de bord a l'import :
ni logging.basicConfig, ni DB, ni app FastAPI, ni client httpx.
Utilisable donc depuis la gateway (server_new.py) et les tests sans perturber
le serveur en cours.

Objectif : la cle de cache porte sur le payload NORMALISE, pas sur le payload
brut. "Bonjour !" et "bonjour" doivent tomber dans la meme entree.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, Optional

__all__ = [
    "Normalizer",
    "normalize_payload",
    "cache_key",
    "cache_key_contextual",
    "canonical",
    "text_blocks",
    "get_default_normalizer",
    "GEN_FIELDS",
]

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RULES_PATH = PROJECT_ROOT / "config" / "normalization_rules.json"

# Champs sans effet sur la sortie du modele : exclus de la cle de cache.
CACHE_KEY_IGNORED = {"stream", "stream_options", "user", "metadata"}

# Champs de GENERATION qui changent la reponse : ils font partie de la cle.
# Source UNIQUE : icy_semantic.py l'importe (plus de doublon qui diverge).
GEN_FIELDS = ("model", "temperature", "top_p", "seed", "response_format",
              "max_tokens", "max_completion_tokens", "n", "stop", "logit_bias",
              "frequency_penalty", "presence_penalty", "reasoning_effort",
              "logprobs", "top_logprobs")

# Bloc volatil injecte par Hermes en fin de message ("Retrieved skills (top-K relevant ...)").
# Il change a chaque requete et empeche tout HIT : retire de la CLE uniquement.
_VOLATILE_TAIL = re.compile(r"retrieved skills\W*top\W?k relevant to your query.*$", re.DOTALL)

# Metadata de session injectee par Hermes dans le system prompt
# ("Conversation started: Sunday, November 01, 2026 (America/Montreal, EST, UTC-05:00)").
# Change a chaque session -> retire de la CLE de cache (system prompt uniquement,
# JAMAIS dans les messages utilisateur qui peuvent contenir des dates legitimes).
_VOLATILE_SYSTEM_DATES = re.compile(
    r"Conversation started:.*?(?:UTC[+-]\d{2}:\d{2})\)?",
    re.DOTALL | re.IGNORECASE,
)


# --- Normalisation des nombres (source UNIQUE du projet) ----------------------
# "two plus two" -> "2+2".
# Les operateurs verbaux ne sont convertis qu'entre DEUX operands numeriques.
# Le remplacement global (" plus " -> "+") cassait le francais :
# "Donne-moi plus de details" -> "Donne-moi+de details" (cle de cache fausse
# + embedding pollue). Idem "il y a plus de 3 fichiers" -> "il y a+de 3".
_NUM_WORDS = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
              "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
              "ten": "10"}
_ARITH_OPS = (("plus", "+"), ("minus", "-"), ("times", "*"), ("divided by", "/"))
# (?<=[\d\)]) = operande gauche ; (?=[\d\(]) = operande droit.
_ARITH_RE = {
    op: re.compile(r"(?<=[\d\)])\s+" + re.escape(op) + r"\s+(?=[\d\(])")
    for op, _ in _ARITH_OPS
}


def normalize_numbers(t: str) -> str:
    """Mots-nombres -> chiffres, operateurs verbaux -> symboles.

    "What is two plus two?"  -> "What is 2+2?"
    "Donne-moi plus de details" -> INCHANGE ("plus" n'est pas un operateur).
    """
    if not t:
        return t
    for w, d in _NUM_WORDS.items():
        t = re.sub(rf"\b{w}\b", d, t)
    for op, sym in _ARITH_OPS:
        t = _ARITH_RE[op].sub(sym, t)
    return t


def canonical(obj: Any) -> str:
    """JSON canonique (cles triees, separateurs compacts) -> hachage stable."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


class Normalizer:
    """Pipeline : NFKD -> lowercase -> Aho-Corasick (politesse/synonymes) -> accents -> ponctuation."""

    def __init__(self, rules_path: Path = DEFAULT_RULES_PATH):
        self.rules_path = Path(rules_path)
        self.config: Dict[str, Any] = {}
        self.automaton = None
        self.regex_compiled = []
        self.unicodedata = unicodedata
        # Ne supprime que la ponctuation de phrase. +-*/=<>%^&|()[]{} etc. sont conserves :
        # "12+2" et "1+22" ne doivent PAS partager la meme cle de cache.
        self.cleanup_regex = re.compile(r"[!?.,;:'\"`\u00b4\u201c\u201d\u2018\u2019\u00ab\u00bb\u00a1\u00bf\u2026]", re.UNICODE)
        self.space_regex = re.compile(r"\s+")

        if self.rules_path.exists():
            with open(self.rules_path, "r", encoding="utf-8") as f:
                self.config = json.load(f)
        else:  # degrade proprement plutot que de planter
            self.config = {"rules": []}

        try:
            import ahocorasick
            self.automaton = ahocorasick.Automaton()
            for rule in self.config.get("rules", []):
                pattern = rule["pattern"].lower()
                self.automaton.add_word(pattern, (pattern, rule["replace"]))
            self.automaton.make_automaton()
        except Exception:
            self.automaton = None
            for rule in self.config.get("rules", []):
                self.regex_compiled.append(
                    (re.compile(r"\b" + re.escape(rule["pattern"].lower()) + r"\b", re.IGNORECASE), rule["replace"])
                )

    # -- normalisation de texte brut -------------------------------------
    def normalize(self, text: str) -> str:
        if not isinstance(text, str) or not text:
            return ""
        text = self.unicodedata.normalize("NFKD", text)
        text = text.lower()
        text = self._replace_rules(text)
        # DELTA-002: normalisation des nombres ("two plus two" → "2+2")
        text = self._normalize_numbers(text)
        text = "".join(
            c for c in self.unicodedata.normalize("NFD", text) if self.unicodedata.category(c) != "Mn"
        )
        text = self.cleanup_regex.sub("", text)
        text = self.space_regex.sub(" ", text).strip()
        return _VOLATILE_TAIL.sub("", text).strip()

    def _replace_rules(self, text: str) -> str:
        if self.automaton:
            def _isw(c: str) -> bool:
                return c.isalnum() or c == "_" or self.unicodedata.category(c) == "Mn"
            cands = []
            for end_idx, (pattern, replacement) in self.automaton.iter(text):
                s, e = end_idx - len(pattern) + 1, end_idx + 1
                if s > 0 and _isw(pattern[0]) and _isw(text[s - 1]):
                    continue
                if e < len(text) and _isw(pattern[-1]) and _isw(text[e]):
                    continue
                cands.append((s, e, replacement))
            cands.sort(key=lambda t: (t[0], -(t[1] - t[0])))
            out, pos = [], 0
            for s, e, rep in cands:
                if s < pos:
                    continue
                out.append(text[pos:s])
                out.append(rep)
                pos = e
            out.append(text[pos:])
            return "".join(out)
        for pattern, replacement in self.regex_compiled:
            text = pattern.sub(replacement, text)
        return text

    def _normalize_numbers(self, text: str) -> str:
        """DELTA-002: convertit mots-nombres → chiffres et opérateurs verbaux → symboles."""
        return normalize_numbers(text)

    def get_hash(self, normalized_text: str) -> str:
        return hashlib.sha256((normalized_text or "").encode("utf-8")).hexdigest()


_DEFAULT: Optional[Normalizer] = None


def get_default_normalizer(rules_path: Path = DEFAULT_RULES_PATH) -> Normalizer:
    """Instance partagee (construction lazy, thread-safe par GIL sur l'assignation)."""
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = Normalizer(rules_path)
    return _DEFAULT


def text_blocks(content: Any) -> list:
    """Normalise le contenu textuel d'un message ; les blocs non textuels sont intacts.

    - str  -> texte normalise
    - list -> chaque bloc {"type": "text", "text": ...} est normalise, les autres
      (image_url, input_audio, tool_use...) sont conserves tels quels.
    """
    if isinstance(content, str):
        return get_default_normalizer().normalize(content)
    if isinstance(content, list):
        out = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                b = dict(block)
                b["text"] = get_default_normalizer().normalize(block["text"])
                out.append(b)
            else:
                out.append(block)
        return out
    return content


def strip_system_dates(text: Any) -> Any:
    """Retire les metadata de session volatiles (Conversation started: ...) du system prompt.

    Applique UNIQUEMENT sur le champ 'system' — jamais sur les messages utilisateur.
    """
    if isinstance(text, str):
        return _VOLATILE_SYSTEM_DATES.sub("", text).strip()
    if isinstance(text, list):
        out = []
        for block in text:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                b = dict(block)
                b["text"] = _VOLATILE_SYSTEM_DATES.sub("", b["text"]).strip()
                out.append(b)
            else:
                out.append(block)
        return out
    return text


def normalize_payload(body: Dict[str, Any]) -> Dict[str, Any]:
    """Copie du body ou les contenus textuels sont normalises (pour la cle de cache).

    Le body envoye a l'upstream n'est PAS modifie : seule la forme canonique
    servant de cle de cache est normalisee.
    """
    if not isinstance(body, dict):
        return {}
    out: Dict[str, Any] = {k: v for k, v in body.items() if k not in CACHE_KEY_IGNORED}
    for key in ("messages", "system", "prompt", "input"):
        if key in out:
            val = out[key]
            if key == "messages" and isinstance(val, list):
                norm_msgs = []
                for m in val:
                    if not isinstance(m, dict):
                        norm_msgs.append(m)
                        continue
                    nm = {**m, "content": text_blocks(m.get("content"))}
                    # DELTA-004 : `tool_call_id` et les `id` de tool_calls RESTENT dans la cle.
                    # Les effacer fusionnait des conversations differentes : une reponse en cache
                    # pouvait etre rejouee chez un autre client avec un tool_call_id perime.
                    # Correction > taux de hit.
                    norm_msgs.append(nm)
                out[key] = norm_msgs
            elif key == "system":
                out[key] = text_blocks(strip_system_dates(val))
            else:
                out[key] = text_blocks(val)
    return out


def cache_key(body: Dict[str, Any], scope: Optional[Dict[str, Any]] = None) -> str:
    """SHA256 du payload normalise (+ perimetre optionnel : upstream, type d'endpoint)."""
    payload = normalize_payload(body or {})
    if scope:
        payload = {"__scope": scope, "body": payload}
    return hashlib.sha256(canonical(payload).encode("utf-8")).hexdigest()


# =============================================================================
# CLE CONTEXTUELLE (L2) — le cache qui monte sur trafic agentique
# -----------------------------------------------------------------------------
# La cle exacte (cache_key) hash le CORPS COMPLET : system + tools + tout
# l'historique + les tool_call_id. Sur un client agent, l'historique change a
# chaque tour -> une nouvelle cle a chaque tour -> 0 hit. Mesure : 256 entrees
# pour 89 questions reellement posees (100 fois la meme question = 100 cles).
#
# La cle CONTEXTUELLE repond a une AUTRE question : "est-ce que la meme question
# est posee dans le meme ETAT ?" L'etat = (system, tools, trace des outils,
# fenetre de contexte immediate). La reponse est alors rejouable sans etre
# perimee : si l'environnement a change (fichier modifie, autre commande), le
# digest change et le rejeu n'a pas lieu.
#
# Le prefixe "ctx:" garantit que l'espace contextuel ne peut jamaiscollisionner
# avec l'espace exact (cles de 64 hex vs prefixed).
# =============================================================================
def _flat_text(content: Any) -> str:
    """Texte concatene d'un contenu (str ou liste de blocs), normalise."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict):
                t = b.get("text")
                if isinstance(t, str):
                    parts.append(t)
                elif b.get("type") == "tool_result":
                    parts.append(_flat_text(b.get("content")))
            elif isinstance(b, str):
                parts.append(b)
        return " ".join(parts)
    return ""


def _canon(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return canonical(value)
    except Exception:
        return str(value)


def _scrub(message: Dict[str, Any]) -> Dict[str, Any]:
    """Message sans les identifiants volatils (id / tool_call_id).

    Deux executions de la meme action doivent produire le meme digest : les ids
    de tool_call changent a chaque run alors que l'action est identique.
    """
    out = {"role": message.get("role")}
    content = message.get("content")
    if isinstance(content, list):
        blocks = []
        for b in content:
            if isinstance(b, dict):
                bb = {k: v for k, v in b.items() if k not in ("id", "tool_use_id")}
                blocks.append(bb)
            else:
                blocks.append(b)
        out["content"] = blocks
    elif isinstance(content, str):
        out["content"] = content
    calls = []
    for tc in (message.get("tool_calls") or []):
        fn = (tc or {}).get("function") or {}
        calls.append({"name": fn.get("name"), "arguments": _canon(fn.get("arguments"))})
    if calls:
        out["tool_calls"] = calls
    return out


def _tool_trace(messages: list) -> list:
    """Trace des actions de l'agent : (appel, nom, args) + (resultat, texte).

    C'est l'etat de l'ENVIRONNEMENT vu par le modele. Si un fichier a change ou
    si l'agent a execute une autre commande, la trace change -> la cle change ->
    aucune reponse perimee n'est rejouee.
    """
    trace: list = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        for tc in (m.get("tool_calls") or []):
            fn = (tc or {}).get("function") or {}
            trace.append(["call", fn.get("name"), _canon(fn.get("arguments"))])
        content = m.get("content")
        if isinstance(content, list):
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use":
                    trace.append(["call", b.get("name"), _canon(b.get("input"))])
                elif b.get("type") == "tool_result":
                    trace.append(["result", _flat_text(b.get("content"))])
        elif m.get("role") == "tool":
            trace.append(["result", _flat_text(content)])
    return trace


def _last_user_index(messages: list) -> Optional[int]:
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if isinstance(m, dict) and m.get("role") == "user":
            return i
    return None


def strip_volatile(text: Any) -> Any:
    """Retire les dates de session ("Conversation started: ...") d'un texte.

    Ces dates changent a chaque session : les garder dans une cle de cache
    rendrait chaque session distincte pour rien.
    """
    if isinstance(text, str):
        return _VOLATILE_SYSTEM_DATES.sub("", text).strip()
    return text


def system_digest(body: Dict[str, Any]) -> str:
    """Empreinte du system prompt (champ `system` + messages system/developer)."""
    parts: list = []
    sys_val = (body or {}).get("system")
    if isinstance(sys_val, str):
        parts.append(strip_volatile(sys_val))
    elif isinstance(sys_val, list):
        for b in sys_val:
            if isinstance(b, dict) and isinstance(b.get("text"), str):
                parts.append(strip_volatile(b["text"]))
    for m in (body or {}).get("messages") or []:
        if isinstance(m, dict) and m.get("role") in ("system", "developer"):
            parts.append(strip_volatile(_flat_text(m.get("content"))))
    return hashlib.sha256(canonical(parts).encode("utf-8")).hexdigest()


def tools_digest(body: Dict[str, Any]) -> str:
    """Empreinte du jeu d'outils (schemas)."""
    tools = (body or {}).get("tools") or []
    return hashlib.sha256(canonical(tools).encode("utf-8")).hexdigest()


def context_digest(body: Dict[str, Any], ctx_window: int = 2) -> str:
    """Empreinte de l'etat de contexte : trace des outils + fenetre immediate.

    ctx_window = nombre de messages qui precedent la question et qui entrent
    dans l'empreinte. 0 = seule la trace des outils compte (la question est
    alors independante de la conversation mais pas de l'environnement).
    """
    messages = [m for m in ((body or {}).get("messages") or []) if isinstance(m, dict)]
    idx = _last_user_index(messages)
    idx = len(messages) - 1 if idx is None else idx
    window = messages[max(0, idx - max(0, int(ctx_window))):idx]
    payload = {
        "tools": _tool_trace(messages),
        "window": [_scrub(m) for m in window],
    }
    return hashlib.sha256(canonical(payload).encode("utf-8")).hexdigest()


def cache_key_contextual(body: Dict[str, Any], scope: Optional[Dict[str, Any]] = None,
                         ctx_window: int = 2) -> Optional[str]:
    """Cle de cache CONTEXTUELLE (L2). None si la requete n'a pas de question.

    Cle = (champs de generation) + (system) + (tools) + (etat de contexte) +
    (question normalisee). L'upstream n'en fait PAS partie : le router peut
    changer de provider sans perdre le benefit du cache.
    """
    if not isinstance(body, dict):
        return None
    messages = [m for m in (body.get("messages") or []) if isinstance(m, dict)]
    idx = _last_user_index(messages)
    if idx is None:
        return None
    question = _flat_text(text_blocks(messages[idx].get("content")))
    if not question.strip():
        return None
    payload: Dict[str, Any] = {
        "gen": {f: body[f] for f in GEN_FIELDS if f in body},
        "sys": system_digest(body),
        "tools": tools_digest(body),
        "ctx": context_digest(body, ctx_window),
        "q": question,
    }
    if scope:
        payload["scope"] = {k: scope[k] for k in ("kind", "path") if k in scope}
    return "ctx:" + hashlib.sha256(canonical(payload).encode("utf-8")).hexdigest()

