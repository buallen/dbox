"""dbox CLI entry point: subcommand framework (tui/add/list/refresh/run/lark/doctor)."""
from __future__ import annotations

import argparse
from pathlib import Path
import os
import json
import locale
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone

from . import config as config_mod
from . import i18n
from . import paths as paths_mod
from . import refresh as refresh_mod
from .store import Store

_TZ = timezone(timedelta(hours=8))
_VALID_STATUSES = ("todo", "waiting", "snoozed", "done", "archived")


def _ts() -> str:
    return datetime.now(_TZ).strftime("%Y-%m-%d %H:%M:%S")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dbox", description=i18n.t("app.description"))
    parser.add_argument("--data", default=None, help=i18n.t("opt.data.help"))

    sub = parser.add_subparsers(dest="command")
    sub.add_parser("tui", help=i18n.t("cmd.tui.help"))

    add_parser = sub.add_parser("add", help=i18n.t("cmd.add.help"))
    add_parser.add_argument("title")
    add_parser.add_argument("--priority", "--p", dest="priority", default=None, help=i18n.t("opt.add.priority.help"))
    add_parser.add_argument("--due", default=None, help=i18n.t("opt.add.due.help"))
    add_parser.add_argument("--who", default=None, help=i18n.t("opt.add.who.help"))
    add_parser.add_argument("--next", dest="next", default=None, help=i18n.t("opt.add.next.help"))
    add_parser.add_argument("--kind", default=None, help=i18n.t("opt.add.kind.help"))
    add_parser.add_argument("--context", default=None, help=i18n.t("opt.add.context.help"))
    add_parser.add_argument("--wait", action="store_true", help=i18n.t("opt.add.wait.help"))
    add_parser.add_argument("--thread", default=None, help=i18n.t("opt.add.thread.help"))
    add_parser.add_argument("--pr", default=None, help=i18n.t("opt.add.pr.help"))
    add_parser.add_argument("--jira", default=None, help=i18n.t("opt.add.jira.help"))

    list_parser = sub.add_parser("list", help=i18n.t("cmd.list.help"))
    list_parser.add_argument("--json", action="store_true", help=i18n.t("opt.list.json.help"))
    list_parser.add_argument("--status", default=None, help=i18n.t("opt.list.status.help"))
    list_parser.add_argument("--search", default=None, help=i18n.t("opt.list.search.help"))

    refresh_parser = sub.add_parser("refresh", help=i18n.t("cmd.refresh.help"))
    refresh_parser.add_argument("--dry-run", action="store_true", help=i18n.t("opt.dry_run.help"))

    run_parser = sub.add_parser("run", help=i18n.t("cmd.run.help"))
    run_parser.add_argument("item_id")

    think_parser = sub.add_parser("think", help=i18n.t("cmd.think.help"))
    think_parser.add_argument("item_id", nargs="?", default=None)
    think_parser.add_argument("--all", action="store_true", dest="all_items", help=i18n.t("opt.think.all.help"))
    think_parser.add_argument("--limit", type=int, default=10, help=i18n.t("opt.think.limit.help"))
    think_parser.add_argument("--force", action="store_true", help=i18n.t("opt.think.force.help"))

    auto_parser = sub.add_parser("autopilot", help=i18n.t("cmd.autopilot.help"))
    auto_parser.add_argument("--once", action="store_true", help=i18n.t("opt.autopilot.once.help"))
    auto_parser.add_argument("--limit", type=int, default=10, help=i18n.t("opt.autopilot.limit.help"))
    auto_parser.add_argument("--dry-run", action="store_true", help=i18n.t("opt.autopilot.dry_run.help"))
    auto_parser.add_argument("--no-refresh", action="store_true", dest="no_refresh",
                             help=i18n.t("opt.autopilot.no_refresh.help"))
    auto_parser.add_argument("--no-think", action="store_true", dest="no_think",
                             help=i18n.t("opt.autopilot.no_think.help"))
    auto_parser.add_argument("--lark", action="store_true", help=i18n.t("opt.autopilot.lark.help"))

    lark_parser = sub.add_parser("lark", help=i18n.t("cmd.lark.help"))
    lark_sub = lark_parser.add_subparsers(dest="lark_command")
    preview_parser = lark_sub.add_parser("preview", help=i18n.t("cmd.lark.preview.help"))
    preview_parser.add_argument("item_id")
    preview_parser.add_argument("--json", action="store_true", help=i18n.t("opt.lark.json.help"))
    preview_parser.add_argument("--png", metavar="OUT.png", default=None,
                                help=i18n.t("opt.lark.preview.png.help"))
    lark_sub.add_parser("serve", help=i18n.t("cmd.lark.serve.help"))
    lark_sub.add_parser("status", help=i18n.t("cmd.lark.status.help"))
    whoami = lark_sub.add_parser("whoami", help=i18n.tr(
        "用邮箱查你在自己的 DBox 机器人下的 open_id（--save 写进配置）",
        "look up your open_id under your own DBox bot by email (--save writes it to the config)"))
    whoami.add_argument("--email", required=True)
    whoami.add_argument("--save", action="store_true")
    push_parser = lark_sub.add_parser("push", help=i18n.t("cmd.lark.push.help"))
    push_parser.add_argument("--limit", type=int, default=10, help=i18n.t("opt.lark.push.limit.help"))
    push_parser.add_argument("--dry-run", action="store_true", help=i18n.t("opt.lark.push.dry_run.help"))
    push_parser.add_argument("--force", action="store_true", help=i18n.t("opt.lark.push.force.help"))

    sub.add_parser("doctor", help=i18n.t("cmd.doctor.help"))

    init_parser = sub.add_parser("init", help=i18n.tr(
        "一次性设置：探测本机 agent（Claude Code / Codex）、写配置、建数据目录、自检；不交互，适合交给 AI 执行",
        "one-shot setup: detect the local agent (Claude Code / Codex), write config, create the data dir, "
        "run checks; non-interactive, made for an AI assistant to run"))
    init_parser.add_argument("--agent", choices=["auto", "claude", "codex"], default="auto",
                             help=i18n.tr("用哪个本地 agent（默认自动：有 claude 用 claude，否则 codex）",
                                          "which local agent (default auto: claude if present, else codex)"))
    init_parser.add_argument("--model", action="append", default=None,
                             help=i18n.tr("模型，可重复，按顺序降级；默认用命令行自己的默认模型",
                                          "model, repeatable, in fallback order; default: the CLI's own default"))
    init_parser.add_argument("--lang", choices=["zh", "en"], default=None)
    init_parser.add_argument("--github-user", default=None)
    init_parser.add_argument("--jira-url", default=None)
    init_parser.add_argument("--lark-user-id", default=None,
                             help=i18n.tr("Lark 卡片推给谁（你的 open_id）", "who Lark cards go to (your open_id)"))
    init_parser.add_argument("--lark-app-id", default=None)
    init_parser.add_argument("--lark-secret-cmd", default=None,
                             help=i18n.tr("一条输出 App Secret 的命令（不写明文）",
                                          "a command that prints the app secret (never the secret itself)"))
    init_parser.add_argument("--force", action="store_true",
                             help=i18n.tr("覆盖已有配置文件", "overwrite an existing config file"))
    init_parser.add_argument("--json", action="store_true",
                             help=i18n.tr("结果输出成一行 JSON（给 AI 读）", "print the result as one JSON line (for an AI)"))
    return parser


# (name, passed, hint, required). Optional ones never fail `dbox doctor`:
# someone who doesn't use Lark or GitHub (finance, HR…) still gets a green run.
def _doctor_checks(cfg: dict) -> list[tuple[str, bool, str | None, bool]]:
    from .agents import backends as backends_mod

    checks: list[tuple[str, bool, str | None, bool]] = [
        ("python", sys.version_info >= (3, 11), i18n.t("doctor.hint.python"), True),
    ]
    try:
        enc = locale.getpreferredencoding(False)
    except Exception:  # noqa: BLE001 - locale lookup failing must not crash doctor
        enc = ""
    checks.append(("curses_wide_char", enc.lower().replace("-", "") == "utf8", i18n.t("doctor.hint.locale"), True))

    pool = str((cfg.get("agent") or {}).get("pool") or "claude")
    agent = backends_mod.agent_cli(cfg, pool)
    backend = backends_mod.backend_for(pool)
    checks.append((f"agent ({backend})", shutil.which(agent) is not None,
                   i18n.tr(f"装好 {agent} 并登录；或在配置里换模型池（agent.pool = claude / gpt）",
                           f"install {agent} and sign in, or switch pools (agent.pool = claude / gpt)"), True))
    order = ((cfg.get("models") or {}).get(pool) or {}).get("order") or []
    checks.append(("models", bool(order),
                   i18n.tr(f"模型池 {pool} 是空的：跑 dbox init，或在 [models.{pool}] order 里填模型（\"default\" = 用命令行默认模型）",
                           f"pool {pool} is empty: run dbox init, or set [models.{pool}] order (\"default\" = the CLI's default model)"), True))

    lark_cli = cfg.get("lark", {}).get("cli", "lark-cli")
    checks.append(("lark-cli", shutil.which(lark_cli) is not None, i18n.t("doctor.hint.lark_cli", cli=lark_cli), False))
    gh_cli = cfg.get("github", {}).get("cli", "gh")
    checks.append(("gh", shutil.which(gh_cli) is not None, i18n.t("doctor.hint.gh_cli", cli=gh_cli), False))
    checks.append(("font", True, i18n.t("doctor.hint.font"), False))
    return checks


def cmd_doctor(args: argparse.Namespace) -> int:
    checks: list[tuple[str, bool, str | None, bool]] = []
    try:
        cfg = config_mod.load()
        checks.append(("config", True, None, True))
    except config_mod.ConfigError as exc:
        cfg = config_mod.DEFAULTS
        checks.append(("config", False, str(exc), True))

    checks += _doctor_checks(cfg)

    ok = True
    for name, passed, hint, required in checks:
        mark = i18n.t("doctor.ok") if passed else (i18n.t("doctor.fail") if required
                                                     else i18n.tr("未装（可选）", "missing (optional)"))
        print(f"{name}: {mark}")
        if hint and (not passed or name == "font"):
            print(f"  {hint}")
        ok = ok and (passed or not required)
    return 0 if ok else 1


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    return json.dumps(str(value), ensure_ascii=False)     # a TOML basic string


def render_config(tables: dict[str, dict]) -> str:
    """`{"": {top-level keys}, "agent": {...}, "models.claude": {...}}` → TOML text."""
    lines = ["# dbox config — written by `dbox init`; reference: docs/config.md", ""]
    for key, value in (tables.get("") or {}).items():
        lines.append(f"{key} = {_toml_value(value)}")
    for table, values in tables.items():
        if table == "" or not values:
            continue
        lines += ["", f"[{table}]"] + [f"{k} = {_toml_value(v)}" for k, v in values.items()]
    return "\n".join(lines) + "\n"


def set_config_value(table: str, key: str, value) -> None:
    """Set one key in the config file, keeping everything else."""
    import tomllib
    path = paths_mod.config_file()
    data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data.setdefault(table, {})[key] = value
    tables: dict[str, dict] = {"": {}}

    def flatten(prefix: str, node: dict) -> None:
        scalars = {k: v for k, v in node.items() if not isinstance(v, dict)}
        if prefix:
            tables[prefix] = scalars
        else:
            tables[""] = scalars
        for k, v in node.items():
            if isinstance(v, dict):
                flatten(f"{prefix}.{k}" if prefix else k, v)

    flatten("", data)
    text = render_config(tables)
    config_mod._validate(tomllib.loads(text))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def cmd_init(args: argparse.Namespace) -> int:
    """Non-interactive first-time setup, meant to be run by an AI assistant
    following SETUP.md. Never asks anything; reports what it did and what's
    still missing (as JSON with --json)."""
    detected = {name: shutil.which(name) is not None for name in ("claude", "codex", "lark-cli", "gh")}
    agent = args.agent
    if agent == "auto":
        agent = "claude" if detected["claude"] else ("codex" if detected["codex"] else "")
    report: dict = {"detected": detected, "agent": agent or None}
    if not agent:
        report.update(ok=False, error=i18n.tr(
            "本机没有找到 Claude Code（claude）或 Codex（codex）。先装其中一个并登录，再跑 dbox init。",
            "Neither Claude Code (claude) nor Codex (codex) is on PATH. Install and sign in to one, then rerun dbox init."))
        print(json.dumps(report, ensure_ascii=False) if args.json else report["error"])
        return 2
    pool = "claude" if agent == "claude" else "gpt"
    models = args.model or ["default"]
    tables: dict[str, dict] = {"": {}, "agent": {"pool": pool}, f"models.{pool}": {"order": models}}
    # Absolute path: launchd/systemd jobs often run with a PATH that lacks ~/.local/bin and friends.
    found = shutil.which(agent)
    if found:
        tables[agent] = {"cli": found}
    if args.lang:
        tables[""]["lang"] = args.lang
    if args.github_user:
        tables["github"] = {"user": args.github_user}
    if args.jira_url:
        tables["jira"] = {"base_url": args.jira_url}
    lark = {k: v for k, v in (("user_id", args.lark_user_id), ("app_id", args.lark_app_id),
                               ("app_secret_cmd", args.lark_secret_cmd)) if v}
    if lark:
        tables["lark"] = lark

    path = paths_mod.config_file()
    report["config_path"] = str(path)
    if path.exists() and not args.force:
        report["config_written"] = False
        report["note"] = i18n.tr("配置文件已存在，没有覆盖（要覆盖加 --force）",
                                 "config already exists; left untouched (add --force to overwrite)")
    else:
        text = render_config(tables)
        config_mod._validate(__import__("tomllib").loads(text))      # never write a config dbox would reject
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        report["config_written"] = True
    try:
        cfg = config_mod.load()
    except config_mod.ConfigError as exc:
        report.update(ok=False, error=str(exc))
        print(json.dumps(report, ensure_ascii=False) if args.json else str(exc))
        return 1
    data_dir = paths_mod.resolve_data_dir(getattr(args, "data", None), cfg)
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    report["data_dir"] = str(data_dir)
    checks = _doctor_checks(cfg)
    report["checks"] = [{"name": n, "ok": p, "required": r, "hint": None if p else h} for n, p, h, r in checks]
    report["ok"] = all(p or not r for _, p, _, r in checks)
    report["next"] = [
        'dbox add "My first item" --next "try dbox"',
        "dbox refresh",
        "dbox",
    ]
    if detected["lark-cli"]:
        report["next"].insert(0, "lark-cli auth login   # the human signs in once, in their browser")
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(i18n.tr("dbox 已设置好：", "dbox is set up:"))
        print(f"  agent: {agent} ({pool} pool, models: {', '.join(models)})")
        print(f"  config: {path}" + ("" if report["config_written"] else f"  ({report['note']})"))
        print(f"  data: {data_dir}")
        for c in report["checks"]:
            print(f"  {'✓' if c['ok'] else ('✗' if c['required'] else '·')} {c['name']}"
                  + (f" — {c['hint']}" if c["hint"] else ""))
        print(i18n.tr("下一步：", "next:"))
        for step in report["next"]:
            print(f"  {step}")
    return 0 if report["ok"] else 1


def cmd_refresh(args: argparse.Namespace) -> int:
    cfg = config_mod.load()
    data_dir = paths_mod.resolve_data_dir(args.data, cfg)
    store = Store(data_dir)
    result = refresh_mod.refresh(store, cfg, dry_run=args.dry_run)
    print(i18n.t("refresh.done", count=len(result.changed_ids)))
    return 0


def _find_item(data: dict, item_id: str) -> dict | None:
    for raw in data.get("items", []):
        if raw.get("id") == item_id:
            return raw
    return None


def cmd_add(args: argparse.Namespace) -> int:
    if args.priority is not None and args.priority not in ("P0", "P1", "P2"):
        print(i18n.t("add.bad_priority"))
        return 1

    watch: list[dict] = []
    if args.thread:
        watch.append({"type": "lark_thread", "thread": args.thread})
    if args.pr:
        repo, _, num = args.pr.rpartition("#")
        if not repo or "/" not in repo or not num.isdigit():
            print(i18n.t("add.bad_pr"))
            return 1
        watch.append({"type": "gh_pr", "repo": repo, "number": int(num), "review": True})
    if args.jira:
        watch.append({"type": "jira", "key": args.jira})

    due = args.due
    if due and re.fullmatch(r"\d{2}-\d{2}", due):
        due = f"{datetime.now(_TZ).year}-{due}"

    cfg = config_mod.load()
    data_dir = paths_mod.resolve_data_dir(args.data, cfg)
    store = Store(data_dir)
    with store.locked():
        data = store.load(force=True)
        items = data.setdefault("items", [])
        existing_nums = [int(it["id"][1:]) for it in items
                          if it.get("id", "").startswith("D") and it["id"][1:].isdigit()]
        item_id = f"D{(max(existing_nums) + 1) if existing_nums else 1:02d}"
        items.append({
            "id": item_id, "title": args.title, "kind": args.kind or "跟进",
            "priority": args.priority or "P1", "status": "waiting" if args.wait else "todo",
            "who": args.who or "", "due": due, "next": args.next or "",
            "context": args.context or "", "links": [], "watch": watch,
            "created": _ts(), "history": [{"at": _ts(), "by": "cli", "note": i18n.t("add.history_created")}],
        })
        store.save(data)
    print(i18n.t("item.added", id=item_id))
    return 0


def _search_text(item: dict) -> str:
    parts = [item.get("id", ""), item.get("title", ""), item.get("who", ""),
             item.get("context", ""), item.get("next", ""), item.get("kind", "")]
    return " ".join(p for p in parts if p).lower()


def cmd_list(args: argparse.Namespace) -> int:
    cfg = config_mod.load()
    data_dir = paths_mod.resolve_data_dir(args.data, cfg)
    store = Store(data_dir)
    items = store.load().get("items", [])

    if args.status is not None and args.status != "all":
        if args.status not in _VALID_STATUSES:
            print(i18n.t("list.bad_status", status=args.status))
            return 1
        items = [it for it in items if it.get("status") == args.status]

    if args.search:
        needle = args.search.lower()
        items = [it for it in items if needle in _search_text(it)]

    if args.json:
        print(json.dumps(items, ensure_ascii=False))
        return 0

    if not items:
        print(i18n.t("list.empty"))
        return 0
    for it in items:
        print(f"{it.get('id')}\t{it.get('status')}\t{it.get('priority')}\t{it.get('title')}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from . import db as db_mod
    from .agents import pool as pool_mod
    from .agents import prompts as prompts_mod
    from .agents import backends as backends_mod
    from .agents import runner as runner_mod

    cfg = config_mod.load()
    data_dir = paths_mod.resolve_data_dir(args.data, cfg)
    store = Store(data_dir)
    item_id = args.item_id.upper()
    raw = _find_item(store.load(), item_id)
    if raw is None:
        print(i18n.t("item.not_found", id=item_id))
        return 1

    conn = db_mod.connect(data_dir)
    started = _ts()
    run_id = db_mod.start_run(conn, item_id, i18n.t("run.instruction.manual"), started_at=started)

    prompt = prompts_mod.build_prompt(situation=raw.get("next", ""), context=raw.get("context", ""))
    pool_manager = pool_mod.PoolManager(cfg)
    # 用哪个本地 agent 跟着模型池走：claude → Claude Code，gpt → Codex（dbox/agents/backends.py）
    pool_name = str((cfg.get("agent") or {}).get("pool") or "claude")
    answer_file = runner_mod.log_path(data_dir, run_id).with_suffix(".answer")

    def argv_builder(model: str) -> list[str]:
        return backends_mod.run_argv(cfg, pool_name, model, answer_file)

    result = runner_mod.run_with_pool(
        argv_builder, pool_manager=pool_manager, pool_name=pool_name,
        run_id=run_id, data_dir=data_dir, prompt=prompt,
    )
    if backends_mod.backend_for(pool_name) == "codex":
        result["stdout"] = backends_mod.read_answer(pool_name, result, answer_file)

    finished = _ts()
    # The row stores the vocabulary the TUI and Lark read (dbox/db.py); what we
    # print and log keeps the runner's own finer word, because "timeout" and
    # "pool_exhausted" are different problems to the person reading the output.
    db_mod.finish_run(conn, run_id, result_status=result["status"], finished_at=finished,
                      model=result.get("model"), report_json=json.dumps(result, ensure_ascii=False))
    conn.close()

    with store.locked():
        data = store.load(force=True)
        raw2 = _find_item(data, item_id)
        if raw2 is not None:
            raw2.setdefault("history", []).append(
                {"at": finished, "by": "agent", "note": i18n.t("run.history_note", run_id=run_id, status=result["status"])}
            )
            store.save(data)

    print(i18n.t("run.done", run_id=run_id, status=result["status"]))
    return 0 if result["status"] == "ok" else 1


def _print_think_result(result: dict) -> None:
    item_id = result.get("item_id", "")
    status = result.get("status")
    count = len(result.get("options") or [])
    if status == "ok":
        print(i18n.t("think.generated", id=item_id, n=count, model=result.get("model") or "—"))
    elif status == "cached":
        print(i18n.t("think.cached", id=item_id, n=count))
    else:
        print(i18n.t("think.failed", id=item_id, error=result.get("error") or status))
    for i, option in enumerate(result.get("options") or []):
        mark = "❯" if option.get("recommended") else " "
        why = f" — {option.get('why')}" if option.get("why") else ""
        print(f"  {mark} {i + 1} {option.get('title', '')}"
              f" [{option.get('confidence', 1.0):.2f}]{why}")


def cmd_think(args: argparse.Namespace) -> int:
    """`dbox think <id>` / `dbox think --all --limit N`: generate decision
    options via `dbox/agents/generate.py`. Exit code is 1 when the single
    requested item failed, or when every item in an `--all` batch failed —
    one flaky item must not fail a scheduled batch run."""
    from . import db as db_mod
    from .agents import generate as generate_mod

    if not args.all_items and not args.item_id:
        print(i18n.t("think.need_target"))
        return 1

    cfg = config_mod.load()
    data_dir = paths_mod.resolve_data_dir(args.data, cfg)
    store = Store(data_dir)
    conn = db_mod.connect(data_dir)
    try:
        if args.item_id:
            item_id = args.item_id.upper()
            raw = _find_item(store.load(), item_id)
            if raw is None:
                print(i18n.t("item.not_found", id=item_id))
                return 1
            result = generate_mod.generate(conn, raw, data_dir=data_dir, config=cfg, force=args.force)
            _print_think_result(result)
            return 0 if result["status"] in ("ok", "cached") else 1

        results = generate_mod.generate_all(
            conn, store.load().get("items", []), data_dir=data_dir, config=cfg,
            limit=args.limit, force=args.force,
        )
    finally:
        conn.close()

    if not results:
        print(i18n.t("think.nothing_to_do"))
        return 0
    for result in results:
        _print_think_result(result)
    ok = sum(1 for r in results if r["status"] in ("ok", "cached"))
    print(i18n.t("think.summary", ok=ok, failed=len(results) - ok))
    return 0 if ok else 1


def _lark_client(cfg: dict):
    """A configured `LarkClient`, or `None` when the Lark app isn't set up —
    without `app_id`/`app_secret_cmd` there's nothing to send with, and
    silently running a round with no channel would report every reply as
    undeliverable instead of saying what's actually missing."""
    from .lark import client as lark_client

    lark_cfg = cfg.get("lark", {})
    if not (lark_cfg.get("app_id") and lark_cfg.get("app_secret_cmd")):
        return None
    return lark_client.LarkClient(cfg)


def _print_autopilot(result: dict) -> None:
    for row in result["auto"]:
        # What actually ran; for `--dry-run` (nothing ran) what would have.
        detail = "；".join(r for r in row.get("results") or [] if r) or row.get("plan", "")
        print(i18n.t("autopilot.line.auto", id=row["item_id"], option=row["option"], detail=detail))
    for row in result["ask"]:
        print(i18n.t("autopilot.line.ask", id=row["item_id"], option=row["option"], reason=row["reason"]))
    for row in result["undecided"]:
        print(i18n.t("autopilot.line.undecided", id=row["item_id"], reason=row["reason"]))
    for row in result["errors"]:
        print(i18n.t("autopilot.line.error", id=row["item_id"], error=row["error"]))


def _print_autopilot_push(pushed: dict | None) -> bool:
    """Reports the "需要你决定" cards an `--lark` round pushed; returns whether
    any of them failed to send (a card that never arrived is a failed round,
    not a detail)."""
    if not pushed:
        return False
    if pushed["held"]:
        print(i18n.t("autopilot.push.held", why=pushed["quiet"]))
        return False
    for item_id, error in pushed["errors"]:
        print(i18n.t("lark.push.failed", id=item_id, error=error))
    if pushed["sent"]:
        print(i18n.t("autopilot.push.sent", n=len(pushed["sent"]), ids=" ".join(pushed["sent"])))
    return bool(pushed["errors"])


def cmd_autopilot(args: argparse.Namespace) -> int:
    """`dbox autopilot --once`: refresh → think → run what policy allows.

    `--once` is required rather than implied: this is the one subcommand that
    acts on its own (sends replies, changes item state), so running it has to
    be deliberate. There is no resident mode — a timer (docs/launchd.md,
    docs/systemd.md) calls this once per interval.
    """
    from . import db as db_mod
    from .agents import autopilot as autopilot_mod
    from .notify import base as notify_base

    if not args.once:
        print(i18n.t("autopilot.need_once"))
        return 2

    cfg = config_mod.load()
    data_dir = paths_mod.resolve_data_dir(args.data, cfg)
    store = Store(data_dir)
    conn = db_mod.connect(data_dir)

    channels: list = []
    notifier = None
    client = None
    if args.dry_run:
        channels = [notify_base.DryRunChannel()]
    elif args.lark:
        from .notify import lark as notify_lark

        client = _lark_client(cfg)
        if client is None:
            print(i18n.t("autopilot.lark_not_configured"))
            conn.close()
            return 1
        channels = notify_lark.channels_from_config(client)
        notifier = notify_lark.LarkNotifier(client, conn, cfg)

    pushed: dict | None = None
    push_error = ""
    try:
        result = autopilot_mod.run_once(
            store, conn, cfg, data_dir=data_dir, limit=args.limit,
            do_refresh=not args.no_refresh, do_think=not args.no_think,
            channels=channels, notifier=notifier, dry_run=args.dry_run,
        )
        if client is not None:
            # The round's own 待确认 cards are pushed by `LarkNotifier` as it
            # goes; this covers the other bucket — the items it could neither
            # propose nor carry out, which otherwise stay visible only in the
            # terminal. Inside the `try` because it needs `conn` open.
            from .lark import push as lark_push

            try:
                pushed = lark_push.push_undecided(store, conn, cfg, client, result, limit=args.limit)
            except ValueError as exc:
                # A misconfiguration (`lark.user_id` missing, a malformed
                # `lark.quiet_from`) must not swallow the round: the work is
                # already done and recorded by this point, and a traceback
                # here used to mean the person never saw what was decided.
                push_error = str(exc)
    finally:
        conn.close()

    _print_autopilot(result)
    print(i18n.t("autopilot.summary", auto=len(result["auto"]), needs=autopilot_mod.needs_you(result))
          + (" " + i18n.t("autopilot.dry_run_note") if args.dry_run else ""))
    if push_error:
        print(i18n.t("autopilot.push.error", error=push_error))
    failed_push = _print_autopilot_push(pushed)
    return 1 if (result["errors"] or failed_push or push_error) else 0


def _print_card_preview(card: dict) -> None:
    header = card.get("header", {})
    print(header.get("title", {}).get("content", ""))
    subtitle = header.get("subtitle", {}).get("content", "")
    if subtitle:
        print(subtitle)
    for element in card.get("elements", []):
        if element.get("tag") == "markdown":
            print(element.get("content", ""))
        elif element.get("tag") == "action":
            labels = [b["text"]["content"] for b in element.get("actions", [])]
            print("[" + "] [".join(labels) + "]")


def _print_push(result: dict, *, dry_run: bool) -> int:
    """`dbox lark push` output. A dry run prints each card the way `preview`
    does, so what you read is what would be sent."""
    if result["held"]:
        print(i18n.t("lark.push.held", why=result["quiet"]))
        return 0
    if dry_run:
        if result["quiet"]:
            print(i18n.t("lark.push.quiet_note", why=result["quiet"]))
        for row in result["planned"]:
            _print_card_preview(row["card"])
            print()
        print(i18n.t("lark.push.dry_run", n=len(result["planned"])))
        return 0
    for item_id, error in result["errors"]:
        print(i18n.t("lark.push.failed", id=item_id, error=error))
    if result["sent"]:
        print(i18n.t("lark.push.sent", n=len(result["sent"]), ids=" ".join(result["sent"])))
    elif not result["errors"]:
        print(i18n.t("lark.push.none"))
    return 1 if result["errors"] else 0


def cmd_lark(args: argparse.Namespace) -> int:
    from .lark import commands as lark_commands

    cfg = config_mod.load()
    data_dir = paths_mod.resolve_data_dir(args.data, cfg)
    store = Store(data_dir)

    if args.lark_command == "preview":
        from . import db as db_mod

        conn = db_mod.connect(data_dir)
        try:
            # `cfg` carries jira.base_url: without it a watched Jira key
            # previews as the plain text "Jira ABC-1" instead of a link, so a
            # preview would not match what `push`/`serve` actually send.
            card = lark_commands.item_card(store, args.item_id.upper(), conn, cfg)
        finally:
            conn.close()
        if card is None:
            print(i18n.t("lark.item_not_found", id=args.item_id.upper()))
            return 1
        if args.png:
            from .lark import cardshot

            try:
                out = cardshot.render(card, args.png, cfg=cfg)
            except RuntimeError as exc:  # Pillow isn't installed
                print(str(exc))
                return 2
            print(i18n.t("lark.preview.png_written", path=out["path"], w=out["size"][0],
                         h=out["size"][1], font=out["font"]))
            return 0
        if args.json:
            print(json.dumps(card, ensure_ascii=False))
        else:
            _print_card_preview(card)
        return 0

    if args.lark_command == "whoami":
        from .lark import client as lark_client
        try:
            open_id, err = lark_client.LarkClient(cfg).open_id_by_email(args.email)
        except Exception as exc:  # noqa: BLE001 - one readable line, not a traceback
            open_id, err = None, str(exc)
        if not open_id:
            print(i18n.tr(f"没查到：{err}（先确认 lark.app_id / app_secret_cmd 已配、应用已加 contact:user.id:readonly 权限并发布）",
                          f"not found: {err} (check lark.app_id / app_secret_cmd, and that the app has contact:user.id:readonly and is published)"))
            return 1
        print(open_id)
        if args.save:
            set_config_value("lark", "user_id", open_id)
            print(i18n.tr("已写入配置 lark.user_id", "saved as lark.user_id"))
        return 0
    if args.lark_command == "push":
        from . import db as db_mod
        from .lark import push as lark_push

        client = None
        if not args.dry_run:
            client = _lark_client(cfg)
            if client is None:
                print(i18n.t("lark.push.not_configured"))
                return 1
        conn = db_mod.connect(data_dir)
        try:
            result = lark_push.push(
                store, conn, cfg, client, limit=args.limit, dry_run=args.dry_run, force=args.force)
        except ValueError as exc:  # a malformed quiet-hours value, or no lark.user_id
            print(str(exc))
            return 2
        finally:
            conn.close()
        return _print_push(result, dry_run=args.dry_run)

    if args.lark_command == "serve":
        from . import db as db_mod
        from .lark import bot as lark_bot

        db_mod.connect(data_dir).close()  # fail fast if the data dir isn't writable
        try:
            return lark_bot.serve(cfg, data_dir)
        except RuntimeError as exc:
            # 缺 lark-oapi 或取不到 app secret 时 `client.listen()` 抛 RuntimeError。
            # 不接住就直接甩一屏 traceback（12-02 T17 冒烟发现），而这两种都是
            # 「你还没装/还没配」，照 preview 的 Pillow 分支同样打印一行并退 2。
            print(str(exc))
            return 2

    if args.lark_command == "status":
        from . import db as db_mod

        lark_cfg = cfg.get("lark", {})
        configured = bool(lark_cfg.get("app_id")) and bool(lark_cfg.get("app_secret_cmd"))
        print(i18n.t("lark.status.configured" if configured else "lark.status.not_configured"))
        conn = db_mod.connect(data_dir)
        pending = conn.execute("SELECT COUNT(*) AS n FROM lark_pending WHERE state='open'").fetchone()["n"]
        cards = conn.execute("SELECT COUNT(*) AS n FROM lark_cards").fetchone()["n"]
        conn.close()
        print(i18n.t("lark.status.pending", n=pending))
        print(i18n.t("lark.status.cards", n=cards))
        return 0

    print(i18n.t("cli.not_implemented"))
    return 1


def cmd_tui(args: argparse.Namespace) -> int:
    """打开终端界面：先播启动画面（任意键跳过，DBOX_NO_SPLASH=1 不播），再进主循环。
    第一次运行（还没有配置文件）时先自动跑一遍 `dbox init`，结果给人看一眼再进界面。"""
    if (not paths_mod.config_file().exists() and not os.environ.get("DBOX_NO_INIT")
            and sys.stdin.isatty() and sys.stdout.isatty()):
        print(i18n.tr("第一次运行 dbox，先自动设置一下…", "First run of dbox — setting things up…"))
        init_args = argparse.Namespace(agent="auto", model=None, lang=None, github_user=None, jira_url=None,
                                       lark_user_id=None, lark_app_id=None, lark_secret_cmd=None,
                                       force=False, json=False, data=getattr(args, "data", None))
        cmd_init(init_args)
        try:
            input(i18n.tr("\n按回车进入 dbox（以后用 dbox init --force 可重新设置）",
                          "\nPress Enter to open dbox (rerun setup any time with dbox init --force)"))
        except EOFError:
            pass
    import curses
    import locale
    import time

    from dbox import db as db_mod_tui
    from dbox.tui import app as tui_app
    from dbox.tui import splash
    from dbox.tui import theme as tui_theme

    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    cfg = config_mod.load()
    data_dir = paths_mod.resolve_data_dir(args.data, cfg)
    store = Store(data_dir)
    conn = db_mod_tui.connect(data_dir)

    def _inner(stdscr):
        curses.curs_set(0)
        tui_theme.THEME.setup(((cfg.get("ui") or {}).get("theme")) or None)
        stdscr.bkgd(" ", tui_theme.THEME.base())
        if not splash.skip():
            stdscr.timeout(60)
            start = time.monotonic()
            while True:
                elapsed = time.monotonic() - start
                stdscr.erase()
                splash.draw(stdscr, elapsed)
                stdscr.refresh()
                if stdscr.getch() != -1 or elapsed > splash.total_duration() + 1.5:
                    break
        tui_app.run(stdscr, store, conn, cfg)

    try:
        curses.wrapper(_inner)
    finally:
        conn.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command in (None, "tui"):
        return cmd_tui(args)
    if args.command == "add":
        return cmd_add(args)
    if args.command == "list":
        return cmd_list(args)
    if args.command == "run":
        return cmd_run(args)
    if args.command == "think":
        return cmd_think(args)
    if args.command == "autopilot":
        return cmd_autopilot(args)
    if args.command == "doctor":
        return cmd_doctor(args)
    if args.command == "init":
        return cmd_init(args)
    if args.command == "refresh":
        return cmd_refresh(args)
    if args.command == "lark":
        return cmd_lark(args)

    print(i18n.t("cli.not_implemented"))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
