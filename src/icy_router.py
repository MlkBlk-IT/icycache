#!/usr/bin/env python3
"""Smart Router: routing intelligent par complexite / cout / latence.

Remplace le routing statique (resolve_upstream) quand routing.enabled = true.

Pipeline de decision:
  1. Si l'utilisateur a explicitement nomme un upstream (header/body/path):
     -> mode strict, respecter la demande (pas de routing auto)
  2. Sinon, si routing.mode = "auto":
     a. Classifier la complexite (SIMPLE/MEDIUM/COMPLEX)
     b. Selectionner le model group correspondant
     c. Filtrer les upstreams sains (circuit breaker)
     d. Scorer: 0.40*cout + 0.30*latence + 0.20*sante + 0.10*capacite
     e. Retourner le meilleur upstream

Config attendue (section "routing" dans icycache.gateway.json):
{
  "enabled": true,
  "mode": "auto",          // "strict" | "auto" | "economy"
  "model_groups": {
    "simple": ["omniroute", "lmstudio", "llm7io"],
    "medium": ["omniroute", "groq", "cerebras", "nvidia"],
    "complex": ["omniroute", "nous", "vertex"]
  },
  "weights": {
    "cost": 0.40,
    "latency": 0.30,
    "health": 0.20,
    "capacity": 0.10
  },
  "cost_per_upstream": {
    "omniroute": 0.0,   // free
    "lmstudio": 0.0,    // local free
    "groq": 0.0,        // free tier
    "cerebras": 0.0,    // free tier
    "nvidia": 0.0,      // free tier
    "kilo": 0.0,        // free tier
    "nous": 0.0,        // free
    "vertex": 0.0,      // ADC free
    "openrouter": 0.5,  // mixed
    "openai": 1.0,      // payant
    "anthropic": 1.0    // payant
  }
}
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from icy_complexity import classify_request
from icy_health import HealthTracker

_log = logging.getLogger("IcyCache.router")

# Default model groups si non configure
DEFAULT_MODEL_GROUPS = {
    "SIMPLE": ["omniroute", "lmstudio", "llm7io", "ollama"],
    "MEDIUM": ["omniroute", "groq", "cerebras", "nvidia", "kilo"],
    "COMPLEX": ["omniroute", "nous", "vertex", "groq"],
}

# Default weights
DEFAULT_WEIGHTS = {
    "cost": 0.40,
    "latency": 0.30,
    "health": 0.20,
    "capacity": 0.10,
}

# Default cost per upstream (0 = free, 1 = expensive)
DEFAULT_COSTS = {
    "omniroute": 0.0,
    "lmstudio": 0.0,
    "ollama": 0.0,
    "llm7io": 0.0,
    "groq": 0.0,
    "cerebras": 0.0,
    "nvidia": 0.0,
    "kilo": 0.0,
    "nous": 0.0,
    "vertex": 0.0,
    "huggingface": 0.1,
    "openrouter": 0.3,
    "mistral": 0.3,
    "cloudflare": 0.3,
    "copilot": 0.3,
    "ai-gateway": 0.3,
    "ollama-cloud": 0.3,
    "google-aistudio": 0.3,
    "openai": 1.0,
    "anthropic": 1.0,
}


class SmartRouter:
    """Router intelligent pour la selection d'upstream.

    Thread-safe pour usage async (lecture seule des configs, health tracker
    gere ses propres locks).
    """

    def __init__(
        self,
        config: Dict[str, Any],
        upstreams: Dict[str, Dict[str, Any]],
        health: HealthTracker,
    ):
        self._enabled = bool(config.get("enabled", False))
        self._mode = config.get("mode", "auto")
        self._model_groups = {
            **DEFAULT_MODEL_GROUPS,
            **(config.get("model_groups") or {}),
        }
        self._weights = {**DEFAULT_WEIGHTS, **(config.get("weights") or {})}
        self._costs = {**DEFAULT_COSTS, **(config.get("cost_per_upstream") or {})}
        self._upstreams = upstreams
        self._health = health

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def mode(self) -> str:
        return self._mode

    def select_upstream(
        self,
        body: Dict[str, Any],
        explicit_upstream: Optional[str] = None,
        available_upstreams: Optional[List[str]] = None,
    ) -> Tuple[str, str, Optional[dict]]:
        """Selectionne l'upstream optimal.

        Args:
            body: payload de la requete (pour classification)
            explicit_upstream: upstream demande explicitement par le client
            available_upstreams: liste des upstreams disponibles

        Retourne:
            (upstream_name, source, metadata)
            source = "explicit" | "router" | "default"
            metadata = {"complexity": "MEDIUM", "score": 0.85, ...} ou None
        """
        # 1. Si routing desactive ou mode strict, respecter l'explicite/default
        if not self._enabled:
            if explicit_upstream:
                return explicit_upstream, "explicit", None
            return explicit_upstream or "", "default", None

        # 2. Si l'utilisateur a explicitement nomme un upstream, respecter (strict)
        if explicit_upstream and self._mode == "strict":
            return explicit_upstream, "explicit", None

        # 3. Mode auto: classifier + scorer
        level, score = classify_request(body)

        # Recuperer le model group correspondant
        group = self._model_groups.get(level, self._model_groups.get("MEDIUM", []))

        # Filtrer par upstreams disponibles
        if available_upstreams:
            group = [u for u in group if u in available_upstreams]
        else:
            group = [u for u in group if u in self._upstreams]

        # Filtrer par kind compatible (si body demande un kind specifique)
        # Filtrer par sante (circuit breaker)
        healthy = [u for u in group if self._health.is_healthy(u)]

        if not healthy:
            # Tous en cooldown: fallback au group complet (best effort)
            _log.warning(
                "ROUTER: all upstreams in group %s unhealthy, using full group",
                level,
            )
            healthy = group

        if not healthy:
            # Rien: retourner l'explicite ou default
            if explicit_upstream:
                return explicit_upstream, "explicit", None
            return "", "default", {"error": "no_healthy_upstream", "level": level}

        # 4. Scorer chaque upstream
        best_upstream = None
        best_score = -1.0
        scores = {}

        for upstream in healthy:
            s = self._score(upstream)
            scores[upstream] = round(s, 3)
            if s > best_score:
                best_score = s
                best_upstream = upstream

        if best_upstream is None:
            if explicit_upstream:
                return explicit_upstream, "explicit", None
            return "", "default", {"error": "no_upstream_scored", "level": level}

        metadata = {
            "complexity": level,
            "complexity_score": score,
            "selected": best_upstream,
            "selected_score": round(best_score, 3),
            "scores": scores,
            "mode": self._mode,
        }

        return best_upstream, "router", metadata

    def _score(self, upstream: str) -> float:
        """Score un upstream: 0.40*cost + 0.30*latency + 0.20*health + 0.10*capacity.

        Tous les composants normalises 0-1. Score eleve = preferable.
        """
        w = self._weights

        # Cost: 0 = free (meilleur), 1 = payant (pire). Inverser pour le score.
        cost = self._costs.get(upstream, 0.5)
        cost_score = 1.0 - cost  # free = 1.0, payant = 0.0

        # Latency: EMA en ms. Normaliser: 0ms = 1.0, 5000ms = 0.0
        lat_ms = self._health.avg_latency_ms(upstream)
        latency_score = max(0.0, 1.0 - (lat_ms / 5000.0)) if lat_ms > 0 else 0.5

        # Health: 0.0-1.0 depuis le tracker
        health_score = self._health.health_score(upstream)

        # Capacity: base sur la config (max_concurrent, etc). Default = 0.5
        cfg = self._upstreams.get(upstream, {})
        max_conc = cfg.get("max_concurrent", 32)
        # Simple: local upstreams ont plus de capacite, cloud peut etre limite
        base_url = cfg.get("base_url", "")
        if "127.0.0.1" in base_url or "localhost" in base_url:
            capacity_score = min(1.0, max_conc / 64)
        else:
            capacity_score = min(0.8, max_conc / 64)

        return (
            w["cost"] * cost_score
            + w["latency"] * latency_score
            + w["health"] * health_score
            + w["capacity"] * capacity_score
        )

    def get_routing_info(self) -> dict:
        """Retourne l'etat du router pour le dashboard."""
        return {
            "enabled": self._enabled,
            "mode": self._mode,
            "model_groups": self._model_groups,
            "weights": self._weights,
            "health": self._health.snapshot(),
        }
