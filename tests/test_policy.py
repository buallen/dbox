from dbox import policy


def test_whitelisted_reply_no_commitment_is_auto() -> None:
    action = {"type": "reply", "to": "ou_xxx", "text": "收到，明天前回你"}
    result = policy.decide(action, policy="balanced", contact_whitelisted=True)
    assert result["decision"] == "auto"


def test_reply_with_date_commitment_asks() -> None:
    action = {"type": "reply", "to": "ou_xxx", "text": "12-05 前上线"}
    result = policy.decide(action, policy="balanced", contact_whitelisted=True)
    assert result["decision"] == "ask"


def test_shell_action_always_asks() -> None:
    action = {"type": "shell", "cmd": "git push origin main"}
    for tier in ("conservative", "balanced", "aggressive"):
        assert policy.decide(action, policy=tier)["decision"] == "ask"


def test_status_change_is_auto() -> None:
    action = {"type": "status", "to": "done"}
    result = policy.decide(action, policy="balanced")
    assert result["decision"] == "auto"


def test_low_confidence_asks() -> None:
    action = {"type": "reply", "to": "ou_xxx", "text": "ok"}
    result = policy.decide(action, policy="aggressive", confidence=0.4, threshold=0.6)
    assert result["decision"] == "ask"


def test_conservative_always_asks_for_reply() -> None:
    action = {"type": "reply", "to": "ou_xxx", "text": "ok"}
    result = policy.decide(action, policy="conservative", contact_whitelisted=True)
    assert result["decision"] == "ask"


def test_aggressive_auto_sends_to_non_whitelisted_but_asks_on_delete() -> None:
    reply = {"type": "reply", "to": "ou_stranger", "text": "ok"}
    assert policy.decide(reply, policy="aggressive", contact_whitelisted=False)["decision"] == "auto"

    delete = {"type": "delete", "id": "D1"}
    assert policy.decide(delete, policy="aggressive")["decision"] == "ask"


def test_item_override_wins_over_global_policy() -> None:
    action = {"type": "reply", "to": "ou_xxx", "text": "ok"}
    config = {"items": {"D12": {"policy": "conservative"}}}
    result = policy.decide(action, policy="balanced", contact_whitelisted=True, item_id="D12", config=config)
    assert result["decision"] == "ask"

    # another item without an override still uses the global policy
    result_other = policy.decide(action, policy="balanced", contact_whitelisted=True, item_id="D13", config=config)
    assert result_other["decision"] == "auto"


def test_balanced_asks_for_non_whitelisted_reply() -> None:
    action = {"type": "reply", "to": "ou_stranger", "text": "ok"}
    result = policy.decide(action, policy="balanced", contact_whitelisted=False)
    assert result["decision"] == "ask"
