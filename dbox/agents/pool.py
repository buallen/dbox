"""Model pool selection with per-model cooldown and in-order degradation.

Reads `[models.claude] order=[...]` / `[models.gpt] order=[...]` from config
(dbox/config.py). The two pools never substitute for each other unless
`[models] cross_pool_fallback = true`.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

POOL_NAMES = ("claude", "gpt")


@dataclass
class ModelPool:
    """One named pool (e.g. "claude"): picks the first model in `order` that
    isn't currently cooling down."""

    name: str
    order: list[str]
    cooldown_seconds: float = 300.0
    _cooldown_until: dict[str, float] = field(default_factory=dict)

    def mark_cooldown(self, model: str, *, until: float | None = None, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self._cooldown_until[model] = now + self.cooldown_seconds if until is None else until

    def clear_cooldown(self, model: str) -> None:
        self._cooldown_until.pop(model, None)

    def is_cooled_down(self, model: str, *, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return self._cooldown_until.get(model, 0.0) > now

    def pick(self, *, now: float | None = None) -> str | None:
        for model in self.order:
            if not self.is_cooled_down(model, now=now):
                return model
        return None


class PoolManager:
    """Owns the `claude` and `gpt` pools for one config."""

    def __init__(self, config: dict[str, Any] | None, *, cooldown_seconds: float = 300.0) -> None:
        models_cfg = (config or {}).get("models", {}) or {}
        self.cross_pool_fallback = bool(models_cfg.get("cross_pool_fallback", False))
        self.pools: dict[str, ModelPool] = {
            name: ModelPool(name, list(models_cfg.get(name, {}).get("order", [])), cooldown_seconds=cooldown_seconds)
            for name in POOL_NAMES
        }

    def mark_cooldown(self, pool_name: str, model: str, *, until: float | None = None, now: float | None = None) -> None:
        self.pools[pool_name].mark_cooldown(model, until=until, now=now)

    def pick(self, pool_name: str, *, now: float | None = None) -> dict[str, Any]:
        """Returns `{"model": ..., "pool": pool_name}`, or on exhaustion
        (and, if a cross-pool fallback model was found, that pool's name
        instead), `{"model": None, "pool": None, "error": "pool_exhausted"}`."""
        pool = self.pools.get(pool_name)
        if pool is None:
            return {"model": None, "pool": None, "error": "unknown_pool"}

        model = pool.pick(now=now)
        if model is not None:
            return {"model": model, "pool": pool_name}

        if self.cross_pool_fallback:
            for other_name, other_pool in self.pools.items():
                if other_name == pool_name:
                    continue
                other_model = other_pool.pick(now=now)
                if other_model is not None:
                    return {"model": other_model, "pool": other_name}

        return {"model": None, "pool": None, "error": "pool_exhausted"}
