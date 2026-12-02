"""CLI subcommand tests: add/list/run/lark status/doctor.

`dbox run` must never shell out to the real `claude` binary during tests —
the project forbids nested `claude` invocations from the test/CI process —
so every test exercising it overrides `claude.cli` (dbox/config.py) to
`/bin/echo`, a harmless stand-in that ignores stdin and always exits 0.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from dbox import cli, config as config_mod, db as db_mod
from dbox.store import Store


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test gets its own (nonexistent) config file, so `config.load()`
    inside the CLI functions resolves to clean defaults rather than
    whatever `~/.config/dbox/config.toml` happens to contain on this
    machine."""
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: tmp_path / "unused-config.toml")


def _store_with(tmp_path: Path, items: list[dict]) -> Store:
    store = Store(tmp_path)
    store.save({"version": 1, "items": items, "last_refresh": None})
    return store


def _run_cli(argv: list[str]) -> int:
    return cli.main(argv)


def test_add_creates_item_with_sequential_id(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [{"id": "D01", "title": "existing", "status": "todo"}])
    rc = _run_cli(["--data", str(tmp_path), "add", "新事项", "--who", "小明", "--next", "跟进一下"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "D02" in out

    items = Store(tmp_path).load(force=True)["items"]
    added = items[-1]
    assert added["id"] == "D02"
    assert added["title"] == "新事项"
    assert added["who"] == "小明"
    assert added["status"] == "todo"
    assert added["history"][0]["note"] == "新建"


def test_add_wait_flag_sets_waiting_status(tmp_path: Path) -> None:
    _run_cli(["--data", str(tmp_path), "add", "等对方", "--wait"])
    items = Store(tmp_path).load(force=True)["items"]
    assert items[0]["status"] == "waiting"


def test_add_due_short_form_gets_current_year(tmp_path: Path) -> None:
    _run_cli(["--data", str(tmp_path), "add", "有截止日", "--due", "12-25"])
    items = Store(tmp_path).load(force=True)["items"]
    assert items[0]["due"].endswith("-12-25")
    assert len(items[0]["due"]) == len("YYYY-12-25")


def test_add_jira_and_pr_attach_watches(tmp_path: Path) -> None:
    _run_cli(["--data", str(tmp_path), "add", "带关联", "--jira", "CB-123", "--pr", "example/repo#45"])
    item = Store(tmp_path).load(force=True)["items"][0]
    types = {w["type"] for w in item["watch"]}
    assert types == {"jira", "gh_pr"}
    pr_watch = next(w for w in item["watch"] if w["type"] == "gh_pr")
    assert pr_watch["repo"] == "example/repo"
    assert pr_watch["number"] == 45


def test_add_rejects_bad_priority(tmp_path: Path, capsys) -> None:
    rc = _run_cli(["--data", str(tmp_path), "add", "坏优先级", "--priority", "P9"])
    assert rc == 1
    assert not Store(tmp_path).load(force=True)["items"]


def test_add_rejects_bad_pr_format(tmp_path: Path) -> None:
    rc = _run_cli(["--data", str(tmp_path), "add", "坏PR", "--pr", "not-a-valid-pr"])
    assert rc == 1
    assert not Store(tmp_path).load(force=True)["items"]


def test_add_rejects_pr_missing_owner_slash(tmp_path: Path) -> None:
    rc = _run_cli(["--data", str(tmp_path), "add", "缺owner", "--pr", "repo#123"])
    assert rc == 1
    assert not Store(tmp_path).load(force=True)["items"]


def test_list_json_defaults_to_all_statuses(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [
        {"id": "D01", "title": "a", "status": "todo"},
        {"id": "D02", "title": "b", "status": "done"},
        {"id": "D03", "title": "c", "status": "archived"},
    ])
    rc = _run_cli(["--data", str(tmp_path), "list", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out) == 3


def test_list_status_filter(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [
        {"id": "D01", "title": "a", "status": "todo"},
        {"id": "D02", "title": "b", "status": "done"},
    ])
    rc = _run_cli(["--data", str(tmp_path), "list", "--json", "--status", "todo"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert [it["id"] for it in out] == ["D01"]


def test_list_status_all_is_equivalent_to_no_filter(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [
        {"id": "D01", "title": "a", "status": "todo"},
        {"id": "D02", "title": "b", "status": "done"},
    ])
    rc = _run_cli(["--data", str(tmp_path), "list", "--json", "--status", "all"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out) == 2


def test_list_bad_status_fails_with_hint(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [{"id": "D01", "title": "a", "status": "todo"}])
    rc = _run_cli(["--data", str(tmp_path), "list", "--json", "--status", "nonsense"])
    assert rc == 1
    assert "nonsense" in capsys.readouterr().out


def test_list_search_matches_title_case_insensitively(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [
        {"id": "D01", "title": "核对发布清单", "status": "todo"},
        {"id": "D02", "title": "回复客户工单", "status": "todo"},
    ])
    rc = _run_cli(["--data", str(tmp_path), "list", "--json", "--search", "客户"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert [it["id"] for it in out] == ["D02"]


def test_list_human_output_when_no_items(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [])
    rc = _run_cli(["--data", str(tmp_path), "list"])
    assert rc == 0
    assert capsys.readouterr().out.strip() != ""


def test_run_unknown_item_fails(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [])
    rc = _run_cli(["--data", str(tmp_path), "run", "D99"])
    assert rc == 1
    assert "D99" in capsys.readouterr().out


def test_run_pool_exhausted_never_spawns_claude(tmp_path: Path, capsys) -> None:
    """No models configured (the default) -> pool_exhausted, and the run
    row reflects that without ever touching a subprocess."""
    _store_with(tmp_path, [{"id": "D01", "title": "跟进一下", "status": "todo", "next": "核实一下"}])
    rc = _run_cli(["--data", str(tmp_path), "run", "D01"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "pool_exhausted" in out

    conn = db_mod.connect(tmp_path)
    row = conn.execute("SELECT * FROM runs WHERE item_id='D01'").fetchone()
    # The row speaks the readers' vocabulary (dbox/db.py), with the runner's
    # own word kept as the 上次失败 reason the detail pane prints.
    assert row["status"] == db_mod.RUN_FAILED
    assert row["error"] == "模型池全部冷却中"
    conn.close()

    item = Store(tmp_path).load(force=True)["items"][0]
    assert "pool_exhausted" in item["history"][-1]["note"]


def test_run_with_configured_model_runs_via_claude_cli_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """A configured model pool is honored, and the executable it shells
    out to comes from config (`claude.cli`) rather than a literal
    `"claude"` — here overridden to `/bin/echo` so the test never invokes
    the real `claude` CLI."""
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    config_path = config_dir / "config.toml"
    config_path.write_text(
        '[claude]\ncli = "/bin/echo"\n[models.claude]\norder = ["fake-model"]\n', encoding="utf-8"
    )
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)

    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "跟进一下", "status": "todo", "next": "核实一下"}])
    rc = _run_cli(["--data", str(data_dir), "run", "D01"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "ok" in out

    conn = db_mod.connect(data_dir)
    row = conn.execute("SELECT * FROM runs WHERE item_id='D01'").fetchone()
    assert row["status"] == db_mod.RUN_DONE
    assert row["error"] is None
    assert row["model"] == "fake-model"
    assert row["finished_at"]
    conn.close()

    item = Store(data_dir).load(force=True)["items"][0]
    assert "run" in item["history"][-1]["note"]


def test_lark_preview_links_jira_with_the_configured_base_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """`preview` has to build the card with the same config `push`/`serve`
    use; without it a watched Jira key previewed as plain text and the
    preview silently disagreed with what would actually be sent."""
    config_path = tmp_path / "config.toml"
    config_path.write_text('[jira]\nbase_url = "https://jira.example/"\n', encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)

    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "核对发布清单", "status": "todo",
                            "watch": [{"type": "jira", "key": "ABC-1"}]}])
    rc = _run_cli(["--data", str(data_dir), "lark", "preview", "D01", "--json"])
    assert rc == 0
    card = json.loads(capsys.readouterr().out)
    assert any("https://jira.example/browse/ABC-1" in e.get("content", "") for e in card["elements"])


class _FakeLarkClient:
    """Records cards instead of sending them. Installed over `cli._lark_client`
    so an `--lark` round never touches the network."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict]] = []

    def send_card(self, receive_id, card):
        self.sent.append((receive_id, card))
        return f"om_{len(self.sent)}", None


def _lark_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _FakeLarkClient:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        '[lark]\napp_id = "cli_example"\napp_secret_cmd = "echo secret"\nuser_id = "ou_me"\n',
        encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)
    client = _FakeLarkClient()
    monkeypatch.setattr(cli, "_lark_client", lambda cfg: client)
    return client


def test_autopilot_lark_round_pushes_what_it_could_not_decide(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """An autopilot round that leaves an item undecided owes you a card: with
    nothing pushed, "需要你决定 1 项" was visible only to whoever happened to
    read the timer's log."""
    client = _lark_configured(tmp_path, monkeypatch)
    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "核对发布清单", "status": "todo", "next": "跟产品确认范围"}])

    rc = _run_cli(["--data", str(data_dir), "autopilot", "--once", "--no-refresh", "--no-think", "--lark"])
    assert rc == 0
    assert [receiver for receiver, _ in client.sent] == ["ou_me"]
    assert client.sent[0][1]["header"]["title"]["content"].endswith("D01")
    assert "D01" in capsys.readouterr().out


def test_autopilot_lark_round_does_not_repush_the_same_card_next_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """A timer runs this every few minutes; the dedup in `dbox/lark/push.py` is
    what keeps that from becoming one card per run."""
    client = _lark_configured(tmp_path, monkeypatch)
    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "核对发布清单", "status": "todo", "next": "跟产品确认范围"}])
    argv = ["--data", str(data_dir), "autopilot", "--once", "--no-refresh", "--no-think", "--lark"]
    _run_cli(argv)
    _run_cli(argv)
    assert len(client.sent) == 1


@pytest.mark.parametrize("lark_config, expected", [
    # Credentials good enough to build a client, but nobody to push to.
    ('[lark]\napp_id = "cli_example"\napp_secret_cmd = "echo secret"\n', "lark.user_id"),
    # A quiet-hours typo: `push()` raises before it looks at anything else.
    ('[lark]\napp_id = "cli_example"\napp_secret_cmd = "echo secret"\nuser_id = "ou_me"\n'
     'quiet_from = "十点"\nquiet_to = "08:00"\n', "lark.quiet_from"),
])
def test_autopilot_lark_round_reports_a_push_misconfiguration_without_losing_the_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, lark_config: str, expected: str
) -> None:
    """The round's own output comes first, the push problem after it. A
    `ValueError` out of `push_undecided()` used to escape `cmd_autopilot()` as
    a traceback, so a timer that was mid-configuration threw away the result of
    work it had already done (and already written to disk)."""
    config_path = tmp_path / "config.toml"
    config_path.write_text(lark_config, encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)
    monkeypatch.setattr(cli, "_lark_client", lambda cfg: _FakeLarkClient())
    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "核对发布清单", "status": "todo", "next": "跟产品确认范围"}])

    rc = _run_cli(["--data", str(data_dir), "autopilot", "--once", "--no-refresh", "--no-think", "--lark"])
    out = capsys.readouterr().out
    assert rc == 1  # the round is not a success: a card you needed never arrived
    assert "需要你决定" in out or "D01" in out  # the round still reported itself
    assert expected in out


def test_autopilot_dry_run_pushes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    client = _lark_configured(tmp_path, monkeypatch)
    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "核对发布清单", "status": "todo", "next": "跟产品确认范围"}])
    rc = _run_cli(["--data", str(data_dir), "autopilot", "--once", "--no-refresh", "--no-think",
                   "--dry-run", "--lark"])
    assert rc == 0
    assert client.sent == []


def test_lark_push_dry_run_prints_the_cards_and_sends_nothing(tmp_path: Path, capsys) -> None:
    """A dry run needs no credentials at all — it is the one way to see what a
    timer would send before giving it an app secret."""
    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "核对发布清单", "status": "todo", "next": "跟产品确认范围"}])
    rc = _run_cli(["--data", str(data_dir), "lark", "push", "--dry-run", "--limit", "3"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "D01" in out and "关闭" in out and "稍后" in out
    conn = db_mod.connect(data_dir)
    assert conn.execute("SELECT COUNT(*) AS n FROM lark_cards").fetchone()["n"] == 0
    conn.close()


def test_lark_push_without_credentials_says_what_is_missing(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [{"id": "D01", "title": "a", "status": "todo", "next": "b"}])
    rc = _run_cli(["--data", str(tmp_path), "lark", "push"])
    assert rc == 1
    assert "lark.app_id" in capsys.readouterr().out


def test_lark_push_dry_run_reports_quiet_hours_without_holding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """Round-the-clock quiet hours: a real push would be held, the dry run
    still has to show the cards (and say so), or there'd be no way to preview
    what the next window will send."""
    config_path = tmp_path / "config.toml"
    config_path.write_text('[lark]\nquiet_from = "00:00"\nquiet_to = "23:59"\n', encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)
    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "核对发布清单", "status": "todo", "next": "跟产品确认范围"}])
    rc = _run_cli(["--data", str(data_dir), "lark", "push", "--dry-run"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "00:00" in out and "D01" in out


def test_lark_push_rejects_a_malformed_quiet_hour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text('[lark]\nquiet_from = "十点"\nquiet_to = "08:00"\n', encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)
    _store_with(tmp_path / "data", [{"id": "D01", "title": "a", "status": "todo", "next": "b"}])
    rc = _run_cli(["--data", str(tmp_path / "data"), "lark", "push", "--dry-run"])
    assert rc == 2
    assert "quiet_from" in capsys.readouterr().out


def test_lark_preview_png_writes_an_image(tmp_path: Path, capsys) -> None:
    pytest.importorskip("PIL", reason="Pillow is only needed to rasterize card illustrations")
    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "核对发布清单", "status": "todo", "next": "跟产品确认范围"}])
    out = tmp_path / "shots" / "D01.png"
    rc = _run_cli(["--data", str(data_dir), "lark", "preview", "D01", "--png", str(out)])
    assert rc == 0
    assert out.exists() and out.stat().st_size > 0
    assert str(out) in capsys.readouterr().out


def test_lark_preview_png_for_unknown_item_writes_nothing(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [])
    out = tmp_path / "D99.png"
    assert _run_cli(["--data", str(tmp_path), "lark", "preview", "D99", "--png", str(out)]) == 1
    assert not out.exists()


def test_lark_status_reports_unconfigured_and_zero_pending(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [])
    rc = _run_cli(["--data", str(tmp_path), "lark", "status"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "0" in out


def test_lark_status_counts_open_pending(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [{"id": "D01", "title": "a", "status": "todo"}])
    conn = db_mod.connect(tmp_path)
    conn.execute(
        "INSERT INTO lark_pending (item_id, card_mid, options_json, created_at, state) VALUES (?, ?, ?, ?, ?)",
        ("D01", "m1", "[]", 0, "open"),
    )
    conn.commit()
    conn.close()

    rc = _run_cli(["--data", str(tmp_path), "lark", "status"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "1" in out


def test_doctor_exit_code_never_above_one(tmp_path: Path) -> None:
    rc = _run_cli(["--data", str(tmp_path), "doctor"])
    assert rc in (0, 1)


def test_doctor_prints_a_line_per_check_with_a_mark(capsys, tmp_path: Path) -> None:
    rc = _run_cli(["--data", str(tmp_path), "doctor"])
    out = capsys.readouterr().out
    for name in ("python", "curses_wide_char", "agent (claude)", "models", "lark-cli", "gh", "font"):
        assert f"{name}:" in out
    assert rc in (0, 1)


def test_doctor_reports_fix_hint_for_missing_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text('[github]\ncli = "no-such-command-anywhere"\n', encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)

    _run_cli(["--data", str(tmp_path), "doctor"])
    out = capsys.readouterr().out
    gh_line = next(line for line in out.splitlines() if line.startswith("gh:"))
    assert "可选" in gh_line or "optional" in gh_line      # gh is optional: reported, never fails doctor
    assert "no-such-command-anywhere" in out


def test_doctor_bad_config_is_reported_but_does_not_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text("not_a_real_key = 1\n", encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)

    rc = _run_cli(["--data", str(tmp_path), "doctor"])
    assert rc == 1


# ---- subprocess smoke: every registered subcommand is really wired up ----
#
# The tests above call `cli.main()` in-process, which can't catch a subcommand
# that argparse accepts but `main()` never dispatches, nor one that dies on an
# uncaught exception on the way out (`dbox lark serve` printed a traceback when
# `lark-oapi` wasn't installed). So each subcommand also gets run as a real
# process here, and the roster is read back out of the parser so a newly added
# subcommand fails `test_every_registered_subcommand_has_a_smoke_case` until
# someone gives it one.

# name -> (argv after `--data <dir>`, acceptable exit codes). `None` means the
# subcommand is covered elsewhere (`tui` needs a terminal: tests/test_tui_pty.py).
SMOKE: dict[str, tuple[list[str], tuple[int, ...]] | None] = {
    "tui": None,
    "add": (["add", "冒烟事项", "--who", "Alice"], (0,)),
    "list": (["list", "--json"], (0,)),
    "refresh": (["refresh", "--dry-run"], (0,)),
    # D99 doesn't exist, so this exercises the wiring without ever spawning a model.
    "run": (["run", "D99"], (1,)),
    "think": (["think", "D99"], (1,)),
    "autopilot": (["autopilot", "--once", "--no-refresh", "--no-think", "--dry-run"], (0,)),
    "doctor": (["doctor"], (0, 1)),
    # Isolated HOME/XDG (see _smoke_env): writes a throwaway config, or exits 2 with no agent on PATH.
    "init": (["init", "--json"], (0, 1, 2)),
    "lark preview": (["lark", "preview", "D01", "--json"], (0,)),
    "lark push": (["lark", "push", "--dry-run", "--limit", "2"], (0,)),
    "lark status": (["lark", "status"], (0,)),
    # No DBox app configured: must say what's missing in one line, not crash.
    "lark whoami": (["lark", "whoami", "--email", "someone@example.com"], (1,)),
    # No lark-oapi / no app secret: has to be one readable line, not a traceback.
    "lark serve": (["lark", "serve"], (2,)),
}


def _registered_subcommands() -> list[str]:
    """Every `name` / `parent child` the parser accepts, read off the parser
    itself rather than hand-listed."""
    names: list[str] = []

    def walk(parser: argparse.ArgumentParser, prefix: str = "") -> None:
        for action in parser._actions:
            if not isinstance(action, argparse._SubParsersAction):
                continue
            for name, child in action.choices.items():
                label = f"{prefix}{name}"
                if any(isinstance(a, argparse._SubParsersAction) for a in child._actions):
                    walk(child, f"{label} ")
                else:
                    names.append(label)

    walk(cli.build_parser())
    return names


def _smoke_data_dir(tmp_path: Path) -> Path:
    """One item, no watch points — `refresh` must not reach for lark-cli / gh /
    the network just because a smoke test ran."""
    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "冒烟用事项", "status": "todo", "priority": "P1",
                            "who": "Alice", "next": "看一眼", "watch": [], "watch_state": {},
                            "history": []}])
    return data_dir


def _smoke_env(home: Path) -> dict[str, str]:
    """`$HOME` and both XDG roots inside the test's tmp dir, so a subprocess can
    neither read the developer's real config nor touch their real data dir.
    `lark.user_id` is set because `lark push --dry-run` needs to know who the
    cards would go to; no app_id/secret, so nothing can reach the network."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("DBOX_")}
    env.update({"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "DBOX_NO_INIT": "1",
                "XDG_DATA_HOME": str(home / ".local" / "share"),
                "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8", "PYTHONIOENCODING": "utf-8"})
    config_dir = home / ".config" / "dbox"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config.toml").write_text('[lark]\nuser_id = "ou_example"\n', encoding="utf-8")
    return env


def test_every_registered_subcommand_has_a_smoke_case() -> None:
    assert sorted(_registered_subcommands()) == sorted(SMOKE), (
        "argparse 里注册的子命令和 SMOKE 表不一致：新增子命令必须同时加一个冒烟用例")


@pytest.mark.parametrize("name", sorted(n for n, case in SMOKE.items() if case is not None))
def test_subcommand_smoke(name: str, tmp_path: Path) -> None:
    argv, codes = SMOKE[name]
    proc = subprocess.run(
        [sys.executable, "-m", "dbox", "--data", str(_smoke_data_dir(tmp_path)), *argv],
        cwd=str(Path(__file__).resolve().parent.parent), env=_smoke_env(tmp_path / "home"),
        capture_output=True, text=True, timeout=120,
    )
    output = proc.stdout + proc.stderr
    assert "Traceback" not in output, f"`dbox {name}` 甩了 traceback：\n{output[-1500:]}"
    assert "尚未实现" not in output, f"`dbox {name}` 注册了但 main() 没接上"
    assert proc.returncode in codes, f"`dbox {name}` 退出码 {proc.returncode}，期望 {codes}：\n{output[-1500:]}"
