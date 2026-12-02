from dbox.agents.pool import PoolManager


def _config(claude_order, gpt_order=(), cross_pool_fallback=False):
    return {
        "models": {
            "claude": {"order": list(claude_order)},
            "gpt": {"order": list(gpt_order)},
            "cross_pool_fallback": cross_pool_fallback,
        }
    }


def test_picks_first_model_in_order() -> None:
    mgr = PoolManager(_config(["a", "b", "c"]))
    assert mgr.pick("claude") == {"model": "a", "pool": "claude"}


def test_skips_cooled_down_models_in_order() -> None:
    mgr = PoolManager(_config(["a", "b", "c"]))
    mgr.mark_cooldown("claude", "a", now=1000)
    assert mgr.pick("claude", now=1000) == {"model": "b", "pool": "claude"}


def test_cooldown_expires_after_window() -> None:
    mgr = PoolManager(_config(["a", "b"]), cooldown_seconds=10)
    mgr.mark_cooldown("claude", "a", now=1000)
    assert mgr.pick("claude", now=1005)["model"] == "b"
    assert mgr.pick("claude", now=1011)["model"] == "a"


def test_pool_exhausted_does_not_fall_back_by_default() -> None:
    mgr = PoolManager(_config(["a"], gpt_order=["g1"]))
    mgr.mark_cooldown("claude", "a", now=1000)
    result = mgr.pick("claude", now=1000)
    assert result == {"model": None, "pool": None, "error": "pool_exhausted"}


def test_cross_pool_fallback_when_enabled() -> None:
    mgr = PoolManager(_config(["a"], gpt_order=["g1"], cross_pool_fallback=True))
    mgr.mark_cooldown("claude", "a", now=1000)
    result = mgr.pick("claude", now=1000)
    assert result == {"model": "g1", "pool": "gpt"}


def test_both_pools_exhausted_even_with_fallback() -> None:
    mgr = PoolManager(_config(["a"], gpt_order=["g1"], cross_pool_fallback=True))
    mgr.mark_cooldown("claude", "a", now=1000)
    mgr.mark_cooldown("gpt", "g1", now=1000)
    assert mgr.pick("claude", now=1000)["error"] == "pool_exhausted"


def test_empty_order_is_immediately_exhausted() -> None:
    mgr = PoolManager(_config([]))
    assert mgr.pick("claude")["error"] == "pool_exhausted"
