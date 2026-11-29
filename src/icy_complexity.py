#!/usr/bin/env python3
"""Classifier heuristique deterministe pour le routing intelligent.

Aucun LLM classifieur. Aucun appel API. Score 0-100 base sur des signaux
extraits du payload uniquement.

Classification:
  SIMPLE  (0-29)   : traduction courte, question factuelle, reformulation
  MEDIUM  (30-64)  : resume structure, explication technique, code simple
  COMPLEX (65-100) : architecture, debugging complexe, raisonnement multi-etapes

Les poids sont des parametres initiaux a calibrer, pas des resultats scientifiques.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Tuple

# Seuils de classification
SIMPLE_MAX = 29
MEDIUM_MAX = 64
# COMPLEX = 65+

# Poids des signaux (somme = 100)
W_TOKENS = 20
W_CODE = 20
W_CONSTRAINTS = 15
W_MULTISTEP = 20
W_CONTEXT = 10
W_TOOLS = 10
W_PRECISION = 5


def _extract_text(msg: Dict[str, Any]) -> str:
    """Extrait le texte d'un message: content str ou liste de blocs."""
    c = msg.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(
            b.get("text", "") for b in c if isinstance(b, dict) and "text" in b
        )
    return ""


def _estimate_tokens(text: str) -> int:
    """Estimation conservative: ~4 chars/token (pas un tokenizer exact)."""
    return max(1, len(text) // 4)


def _total_text(body: Dict[str, Any]) -> str:
    """Concatene system + tous les messages user/assistant."""
    parts = []
    sys_val = body.get("system")
    if isinstance(sys_val, str):
        parts.append(sys_val)
    elif isinstance(sys_val, list):
        parts.extend(
            b.get("text", "") for b in sys_val
            if isinstance(b, dict) and isinstance(b.get("text"), str)
        )
    for m in body.get("messages") or []:
        if isinstance(m, dict):
            parts.append(_extract_text(m))
    return " ".join(parts)


def _has_code(text: str) -> bool:
    """Detecte la presence de code: blocs markdown, fonctions, imports, etc."""
    indicators = [
        r"```", r"def\s+\w+\s*\(", r"function\s+\w+\s*\(",
        r"import\s+\w+", r"from\s+\w+\s+import", r"class\s+\w+\s*[:({]",
        r"console\.log", r"print\s*\(", r"return\s+",
        r"if\s+.*:\s*$", r"for\s+.*\s+in\s+", r"->\s*",
        r"=\s*>\s*", r"\bSELECT\b.*\bFROM\b", r"#include",
        r"package\s+\w+", r"public\s+(class|static|void)",
    ]
    for pat in indicators:
        if re.search(pat, text, re.MULTILINE):
            return True
    return False


def _count_constraints(text: str) -> int:
    """Compte les contraintes explicites: MUST, NEVER, toujours, etc."""
    patterns = [
        r"\b(?:must|never|always|required|obligatoire)\b",
        r"\b(?:do not|don't|ne pas|jamais|toujours)\b",
        r"\b(?:ensure|guarantee|guarantir|verifier)\b",
        r"\b(?:limit|maximum|minimum|cap|seuil)\b",
        r"\b(?:format|schema|structure)\b",
    ]
    count = 0
    for pat in patterns:
        count += len(re.findall(pat, text, re.IGNORECASE))
    return count


def _has_multistep(text: str) -> bool:
    """Detecte des indicateurs de raisonnement multi-etapes."""
    indicators = [
        r"\b(?:step\s+\d|etape\s+\d|first|second|then|finally)\b",
        r"\b(?:premièrement|deuxièlement|ensuite|enfin)\b",
        r"\b(?:analyze|compare|evaluate|design|architect)\b",
        r"\b(?:debug|troubleshoot|investigate|diagnose)\b",
        r"\b(?:refactor|optimize|migrate|integrate)\b",
        r"\b(?:because|therefore|thus|consequently|pourquoi|donc)\b",
        r"\b(?:plan|strategy|approach|workflow|pipeline)\b",
    ]
    for pat in indicators:
        if re.search(pat, text, re.IGNORECASE):
            return True
    return False


def _has_tool_calls(body: Dict[str, Any]) -> bool:
    """Detecte la presence de tools/tool_calls dans le payload."""
    if body.get("tools"):
        return True
    for m in body.get("messages") or []:
        if isinstance(m, dict):
            if m.get("tool_calls") or m.get("tool_call_id"):
                return True
            c = m.get("content")
            if isinstance(c, list):
                for b in c:
                    if isinstance(b, dict) and b.get("type") in ("tool_use", "tool_result"):
                        return True
    return False


def _requires_precision(body: Dict[str, Any]) -> bool:
    """Detecte une demande de precision explicite."""
    text = _total_text(body)
    indicators = [
        r"\b(?:precise|exact|accurate|high.quality|premium)\b",
        r"\b(?:précis|exact|rigoureux|haute qualité|soigné)\b",
        r"\b(?:no errors|zero errors|production.ready)\b",
        r"model.*(?:frontier|best|premium|claude|gpt-4|opus)",
    ]
    for pat in indicators:
        if re.search(pat, text, re.IGNORECASE):
            return True
    return False


def classify_request(body: Dict[str, Any]) -> Tuple[str, int]:
    """Classifie une requete LLM en SIMPLE / MEDIUM / COMPLEX.

    Retourne (niveau, score 0-100).
    Le classifieur ne JAMAIS degrader une requete explicitement exigeante:
    si le body contient un model frontier explicite, force au moins MEDIUM.
    """
    if not isinstance(body, dict):
        return "SIMPLE", 0

    text = _total_text(body)
    tokens = _estimate_tokens(text)

    score = 0

    # 1. Tokens (20%)
    if tokens > 8000:
        score += W_TOKENS
    elif tokens > 3000:
        score += 12
    elif tokens > 1000:
        score += 5

    # 2. Code (20%)
    if _has_code(text):
        score += W_CODE

    # 3. Contraintes (15%)
    n_constraints = _count_constraints(text)
    if n_constraints >= 5:
        score += W_CONSTRAINTS
    elif n_constraints >= 3:
        score += 10
    elif n_constraints >= 1:
        score += 5

    # 4. Raisonnement multi-etapes (20%)
    if _has_multistep(text):
        score += W_MULTISTEP

    # 5. Longueur de contexte (10%)
    if tokens > 16000:
        score += W_CONTEXT
    elif tokens > 4000:
        score += 5

    # 6. Tools et appels structures (10%)
    if _has_tool_calls(body):
        score += W_TOOLS

    # 7. Demande de precision (5%)
    if _requires_precision(body):
        score += W_PRECISION

    score = min(score, 100)

    # Safety: modele explicitement demande = au moins MEDIUM
    model = (body.get("model") or "").lower()
    frontier_models = [
        "claude-3-opus", "claude-3.5-sonnet", "claude-4",
        "gpt-4", "gpt-5", "o1", "o3",
        "gemini-1.5-pro", "gemini-2",
        "deepseek-r1", "deepseek-v3",
    ]
    for fm in frontier_models:
        if fm in model:
            score = max(score, MEDIUM_MAX + 1)
            break

    if score <= SIMPLE_MAX:
        level = "SIMPLE"
    elif score <= MEDIUM_MAX:
        level = "MEDIUM"
    else:
        level = "COMPLEX"

    return level, score
