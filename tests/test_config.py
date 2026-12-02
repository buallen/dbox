from pathlib import Path

import pytest

from dbox import config


def test_defaults_when_no_file(tmp_path: Path) -> None:
    missing = tmp_path / "config.toml"
    cfg = config.load(missing)
    assert cfg["lang"] == "zh"
    assert cfg["policy"] == "balanced"
    assert cfg["data_dir"] is None


def test_file_overrides_defaults(tmp_path: Path) -> None:
    toml_path = tmp_path / "config.toml"
    toml_path.write_text('policy = "aggressive"\n', encoding="utf-8")
    cfg = config.load(toml_path)
    assert cfg["policy"] == "aggressive"
    assert cfg["lang"] == "zh"


def test_unknown_key_raises(tmp_path: Path) -> None:
    toml_path = tmp_path / "config.toml"
    toml_path.write_text('not_a_real_key = 1\n', encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.load(toml_path)


def test_invalid_toml_raises(tmp_path: Path) -> None:
    toml_path = tmp_path / "config.toml"
    toml_path.write_text('this is not valid toml =', encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.load(toml_path)


def test_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    toml_path = tmp_path / "config.toml"
    toml_path.write_text('lang = "zh"\n', encoding="utf-8")
    monkeypatch.setenv("DBOX_LANG", "en")
    cfg = config.load(toml_path)
    assert cfg["lang"] == "en"


def test_env_override_wins_over_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    toml_path = tmp_path / "config.toml"
    toml_path.write_text('policy = "conservative"\n', encoding="utf-8")
    monkeypatch.setenv("DBOX_POLICY", "aggressive")
    cfg = config.load(toml_path)
    assert cfg["policy"] == "aggressive"


def test_nested_table_partial_override_keeps_sibling_defaults(tmp_path: Path) -> None:
    toml_path = tmp_path / "config.toml"
    toml_path.write_text('[lark]\ncli = "custom-lark-cli"\n', encoding="utf-8")
    cfg = config.load(toml_path)
    assert cfg["lark"]["cli"] == "custom-lark-cli"
    assert cfg["lark"]["user_id"] == ""  # untouched sibling default
    assert cfg["jira"]["token_cmd"] == "secret JIRA_API_TOKEN"  # untouched sibling table


def test_unknown_nested_key_raises(tmp_path: Path) -> None:
    toml_path = tmp_path / "config.toml"
    toml_path.write_text('[jira]\nnot_a_real_key = 1\n', encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.load(toml_path)
