import pytest

from dbox import i18n


def test_default_lang_is_zh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DBOX_LANG", raising=False)
    assert i18n.current_lang() == "zh"
    assert "决策" in i18n.t("app.description")


def test_en_lang_via_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DBOX_LANG", "en")
    assert i18n.current_lang() == "en"
    assert "decision" in i18n.t("app.description").lower()


def test_unsupported_lang_falls_back_to_zh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DBOX_LANG", "fr")
    assert i18n.current_lang() == "zh"


def test_missing_key_falls_back_to_key_itself() -> None:
    assert i18n.t("no.such.key") == "no.such.key"


def test_explicit_lang_overrides_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DBOX_LANG", "en")
    assert "决策" in i18n.t("app.description", lang="zh")
