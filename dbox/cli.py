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
from datetime import datetime

from . import config as config_mod
from . import i18n
from . import paths as paths_mod
from .store import Store

_VALID_STATUSES = ("todo", "waiting", "snoozed", "done", "archived")


# Item commands handled by the engine as-is (dbox <cmd> <ID> …).
_ITEM_COMMANDS = (
    ("ls", "纯文本列出「轮到我」和「等对方」", "plain-text list of my-turn and waiting items"),
    ("show", "看某项详情、最近消息、处理记录", "show an item's details, recent messages and history"),
    ("done", "标记完成", "mark done"),
    ("archive", "归档", "archive"),
    ("wait", "改成等对方", "move to waiting"),
    ("todo", "改成轮到我", "move to my turn"),
    ("snooze", "暂缓：dbox snooze <ID> 3d|2h|11-25 [备注]", "snooze: dbox snooze <ID> 3d|2h|11-25 [note]"),
    ("note", "追加处理记录", "append a history note"),
    ("set", "改字段：priority|due|next|title|who", "set a field: priority|due|next|title|who"),
    ("open", "用浏览器打开事项里的链接", "open the item's links in a browser"),
    ("seen", "清 🔔", "clear the 🔔 mark"),
)


def _ts(tz=None) -> str:
    """Now as an item stamp, in `[time] tz` (pass `config.tzinfo(cfg)`); None = this machine's zone."""
    return datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")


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
    refresh_parser.add_argument("ids", nargs="*", help=i18n.tr("只刷新这几项（可只写数字）", "refresh only these items"))
    refresh_parser.add_argument("--dry-run", action="store_true", help=i18n.tr(
        "演练：照常查询和分拣，但不起 agent、不发消息、不写回数据",
        "rehearse: query and triage as usual, but start no agent, send nothing, write nothing"))
    sub.add_parser("cron", help=i18n.tr("定时刷新（08–23 点）并预生成选项", "scheduled refresh (08–23h) plus option pre-generation"))
    sub.add_parser("autocron", help=i18n.tr(
        "定时任务入口：续跑被打断的执行、刷新、预生成、托管、推送",
        "scheduler entry: resume interrupted runs, refresh, pre-generate, hosted mode, push"))
    auto_parser = sub.add_parser("auto", help=i18n.tr(
        "bot 自动处理「不用你判断」的那几轮；--full 再跑一轮托管 B",
        "let the bot handle the rounds that need no judgement; --full adds a hosted-B round"))
    auto_parser.add_argument("rest", nargs=argparse.REMAINDER, help="[N] [--dry] [--full] [--runs N]")

    run_parser = sub.add_parser("run", help=i18n.tr("把一条指令交给 agent 后台执行", "hand an instruction to a background agent run"))
    run_parser.add_argument("item_id")
    run_parser.add_argument("instruction", nargs="*", help=i18n.tr("要 agent 做什么", "what the agent should do"))
    exec_parser = sub.add_parser("exec-run", help=i18n.tr("（内部）执行一次已登记的 run", "(internal) execute one recorded run"))
    exec_parser.add_argument("run_id")

    think_parser = sub.add_parser("think", help=i18n.t("cmd.think.help"))
    think_parser.add_argument("item_id", nargs="?", default=None)
    think_parser.add_argument("--all", action="store_true", dest="all_items", help=i18n.t("opt.think.all.help"))
    think_parser.add_argument("--limit", type=int, default=10, help=i18n.t("opt.think.limit.help"))

    auto_once = sub.add_parser("autopilot", help=i18n.t("cmd.autopilot.help"))
    auto_once.add_argument("--once", action="store_true", help=i18n.t("opt.autopilot.once.help"))
    auto_once.add_argument("--limit", type=int, default=8, help=i18n.t("opt.autopilot.limit.help"))
    auto_once.add_argument("--dry-run", action="store_true", help=i18n.tr(
        "只推演：bot 只说会做什么，不改事项、不派执行", "rehearse: the bot says what it would do, changes nothing"))

    push_now = sub.add_parser("push", help=i18n.tr(
        "立刻把有新选项的卡推到 Lark（不受推送时间窗限制）", "push cards with new options to Lark now (ignores quiet hours)"))
    push_now.add_argument("ids", nargs="*")
    push_now.add_argument("--dry-run", action="store_true", help=i18n.t("opt.lark.push.dry_run.help"))

    sub.add_parser("cost", help=i18n.tr("agent 累计调用次数和花费", "agent call counts and spend"))
    held_parser = sub.add_parser("held", help=i18n.tr(
        "看待审外发的全文：dbox held <编号>；不带编号列出某项的：dbox held --item <ID>",
        "show a held post in full: dbox held <id>; list an item's: dbox held --item <ID>"))
    held_parser.add_argument("id", nargs="?", default=None)
    held_parser.add_argument("--item", default=None)
    engine_parser = sub.add_parser("engine", help=i18n.tr(
        "（内部）界面调用的引擎动作：stdin JSON → stdout JSON", "(internal) engine verb for the UI: JSON in, JSON out"))
    engine_parser.add_argument("verb")

    for name, zh, en in _ITEM_COMMANDS:
        p = sub.add_parser(name, help=i18n.tr(zh, en))
        p.add_argument("rest", nargs=argparse.REMAINDER)

    lark_parser = sub.add_parser("lark", help=i18n.t("cmd.lark.help"))
    lark_sub = lark_parser.add_subparsers(dest="lark_command")
    preview_parser = lark_sub.add_parser("preview", help=i18n.t("cmd.lark.preview.help"))
    preview_parser.add_argument("item_id")
    preview_parser.add_argument("--json", action="store_true", help=i18n.t("opt.lark.json.help"))
    preview_parser.add_argument("--png", metavar="OUT.png", default=None,
                                help=i18n.t("opt.lark.preview.png.help"))
    lark_sub.add_parser("listen", help=i18n.t("cmd.lark.serve.help"))
    lark_sub.add_parser("serve", help=i18n.tr("同 listen", "same as listen"))
    lark_sub.add_parser("refresh", help=i18n.tr(
        "先拉新消息、给缺选项的事项出选项，再立刻推送", "pull new messages, fill missing options, then push now"))
    lark_sub.add_parser("status", help=i18n.t("cmd.lark.status.help"))
    whoami = lark_sub.add_parser("whoami", help=i18n.tr(
        "用邮箱查你在自己的 DBox 机器人下的 open_id（--save 写进配置 [me] lark_open_id）",
        "look up your open_id under your own DBox bot by email (--save writes [me] lark_open_id)"))
    whoami.add_argument("--email", required=True)
    whoami.add_argument("--save", action="store_true")
    push_parser = lark_sub.add_parser("push", help=i18n.t("cmd.lark.push.help"))
    push_parser.add_argument("--limit", type=int, default=5, help=i18n.t("opt.lark.push.limit.help"))
    push_parser.add_argument("--dry-run", action="store_true", help=i18n.t("opt.lark.push.dry_run.help"))
    push_parser.add_argument("--force", action="store_true", help=i18n.t("opt.lark.push.force.help"))

    sub.add_parser("doctor", help=i18n.t("cmd.doctor.help"))

    init_parser = sub.add_parser("init", help=i18n.tr(
        "一次性设置：探测本机 Claude Code、写配置、建数据目录、自检；不交互，适合交给 AI 执行",
        "one-shot setup: detect the local Claude Code, write config, create the data dir, "
        "run checks; non-interactive, made for an AI assistant to run"))
    init_parser.add_argument("--agent", choices=["auto", "claude"], default="auto",
                             help=i18n.tr("用哪个本地 agent（引擎驱动 Claude Code）",
                                          "which local agent (the engine drives Claude Code)"))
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
    checks: list[tuple[str, bool, str | None, bool]] = [
        ("python", sys.version_info >= (3, 11), i18n.t("doctor.hint.python"), True),
    ]
    try:
        enc = locale.getpreferredencoding(False)
    except Exception:  # noqa: BLE001 - locale lookup failing must not crash doctor
        enc = ""
    checks.append(("curses_wide_char", enc.lower().replace("-", "") == "utf8", i18n.t("doctor.hint.locale"), True))

    pool = str((cfg.get("agent") or {}).get("pool") or "claude")
    # the engine drives Claude Code (dbox/engine/agent.py); `[claude] cli` names it
    agent = str((cfg.get("claude") or {}).get("cli") or "claude")
    checks.append(("agent (claude)", shutil.which(agent) is not None,
                   i18n.tr(f"装好 Claude Code（{agent}）并登录", f"install Claude Code ({agent}) and sign in"), True))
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
    detected = {name: shutil.which(name) is not None for name in ("claude", "lark-cli", "gh")}
    agent = "claude" if detected["claude"] else ""
    report: dict = {"detected": detected, "agent": agent or None}
    if not agent:
        report.update(ok=False, error=i18n.tr(
            "本机没有找到 Claude Code（claude）。引擎靠它出选项和执行：先装好并登录，再跑 dbox init。",
            "Claude Code (claude) is not on PATH. The engine drives it for options and runs: install it, "
            "sign in, then rerun dbox init."))
        print(json.dumps(report, ensure_ascii=False) if args.json else report["error"])
        return 2
    pool = "claude"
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


def _engine_setup(args: argparse.Namespace) -> tuple[dict, Path]:
    """Points the engine at this command's config and data directory; child
    processes it starts (agent runs, refreshes) inherit it via DBOX_DATA_DIR."""
    from .engine import conf

    cfg = config_mod.load()
    data_dir = paths_mod.resolve_data_dir(args.data, cfg)
    os.environ["DBOX_DATA_DIR"] = str(data_dir)
    conf.configure(cfg, data_dir)
    return cfg, data_dir


def _exit_code(exc: SystemExit) -> int:
    if exc.code is None or isinstance(exc.code, int):
        return int(exc.code or 0)
    print(exc.code, file=sys.stderr)
    return 1


def _core(args: argparse.Namespace, argv: list[str]) -> int:
    """Runs one engine command (engine/core.py main); a `sys.exit("…")` inside
    it becomes a printed reason and exit code 1, never a traceback."""
    _engine_setup(args)
    from .engine import core

    try:
        core.main(argv)
    except SystemExit as exc:
        return _exit_code(exc)
    return 0


def cmd_held(args: argparse.Namespace) -> int:
    """Prints a held post uncut (who it goes to, the whole text, the whole command), for reading it outside the
    review screen; with --item, lists that item's posts still waiting for review."""
    _engine_setup(args)
    from .engine import postgate

    if args.id:
        try:
            pid = int(str(args.id).lstrip("#"))
        except ValueError:
            print(i18n.tr(f"编号要是数字：{args.id}", f"the id must be a number: {args.id}"), file=sys.stderr)
            return 2
        text = postgate.show(pid)
        if text is None:
            print(i18n.tr(f"没有待审外发 #{pid}", f"no held post #{pid}"), file=sys.stderr)
            return 1
        print(text)
        return 0
    if args.item:
        for r in postgate.held_for(args.item):
            print(f"#{r['id']} {r['run']} → {r['target_name'] or r['target']}")
        return 0
    print(i18n.tr("用法：dbox held <编号> 或 dbox held --item <ID>", "usage: dbox held <id> or dbox held --item <ID>"), file=sys.stderr)
    return 2


def cmd_refresh(args: argparse.Namespace) -> int:
    return _core(args, ["refresh", *args.ids, *(["--dry-run"] if args.dry_run else [])])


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

    cfg = config_mod.load()
    tz = config_mod.tzinfo(cfg)
    due = args.due
    if due and re.fullmatch(r"\d{2}-\d{2}", due):
        due = f"{datetime.now(tz).year}-{due}"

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
            "created": _ts(tz), "history": [{"at": _ts(tz), "by": "cli", "note": i18n.t("add.history_created")}],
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
    """`dbox run <ID> <指令>`: the same path as choosing a 派 agent option."""
    instruction = " ".join(args.instruction).strip()
    if not instruction:
        print(i18n.tr("要写清楚让 agent 做什么：dbox run D12 核对一下线上配置",
                      "say what the agent should do: dbox run D12 check the live config"))
        return 2
    _engine_setup(args)
    from .engine import larkd

    core, ag = larkd.load_core(), larkd.load_agent_mod()
    try:
        item = core.find(core.load(), args.item_id)
    except SystemExit as exc:
        return _exit_code(exc)
    ok, msg = larkd.execute(core, ag, item["id"], {"label": i18n.tr("派 agent 执行", "agent run"),
                                                   "actions": [{"type": "run", "text": instruction}]},
                            surface=i18n.tr("命令行", "CLI"))
    print(msg)
    return 0 if ok else 1


def cmd_exec_run(args: argparse.Namespace) -> int:
    return _core(args, ["exec-run", args.run_id])


def cmd_think(args: argparse.Namespace) -> int:
    """`dbox think <id>` regenerates that item's options now; `--all` pre-generates
    for every my-turn item whose situation changed (at most --limit)."""
    if not args.all_items and not args.item_id:
        print(i18n.t("think.need_target"))
        return 1
    if args.all_items:
        return _core(args, ["agent", str(args.limit)])
    _engine_setup(args)
    from .engine import larkd, verbs

    core, ag = larkd.load_core(), larkd.load_agent_mod()
    try:
        item = core.find(core.load(), args.item_id)
    except SystemExit as exc:
        return _exit_code(exc)
    out = verbs.suggest(larkd, core, ag, {"item_id": item["id"]})
    print(f"{item['id']} {out['message']}")
    return 0 if out.get("ok") else 1


def cmd_autopilot(args: argparse.Namespace) -> int:
    """`dbox autopilot --once` = one scheduler round (`dbox autocron`);
    `--dry-run` only lets the bot say what it would do."""
    if not args.once:
        print(i18n.t("autopilot.need_once"))
        return 2
    if args.dry_run:
        return _core(args, ["auto", str(args.limit), "--dry"])
    return _core(args, ["autocron"])


def cmd_push(args: argparse.Namespace) -> int:
    _engine_setup(args)
    from .engine import larkd

    return larkd.main(["push", "--now", *args.ids, *(["--dry-run"] if args.dry_run else [])])


def cmd_engine(args: argparse.Namespace) -> int:
    _engine_setup(args)
    from .engine import verbs

    return verbs.main([args.verb])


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


def cmd_lark(args: argparse.Namespace) -> int:
    cfg, data_dir = _engine_setup(args)
    from .engine import larkd

    if args.lark_command == "preview":
        core, ag = larkd.load_core(), larkd.load_agent_mod()
        it = next((x for x in core.load().get("items", []) if x.get("id") == args.item_id.upper()), None)
        if it is None:
            print(i18n.t("lark.item_not_found", id=args.item_id.upper()))
            return 1
        gen = ag.cache_get(it["id"], ag.basis(it)) or {"options": []}
        card = larkd.decision_card(core, it, gen)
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
            from .lark import cardshot

            _print_card_preview(cardshot.flatten(card))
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
        cli_id, cli_err = lark_client.cli_open_id(str(cfg.get("lark", {}).get("cli") or "lark-cli"))
        if cli_id:
            print(i18n.tr(f"lark-cli 用户身份下的你：{cli_id}", f"you as lark-cli's user: {cli_id}"))
        if args.save:
            set_config_value("me", "lark_open_id", open_id)
            print(i18n.tr("已写入配置 [me] lark_open_id", "saved as [me] lark_open_id"))
            if cli_id:
                set_config_value("me", "lark_cli_open_id", cli_id)
                print(i18n.tr("已写入配置 [me] lark_cli_open_id", "saved as [me] lark_cli_open_id"))
        if not cli_id:
            print(i18n.tr(f"没查到 lark-cli 用户身份下的你：{cli_err}（先 lark-cli auth login，或手动填 [me] lark_cli_open_id）",
                          f"could not read you as lark-cli's user: {cli_err} (run lark-cli auth login, "
                          "or fill [me] lark_cli_open_id by hand)"))
            return 1 if args.save else 0
        return 0

    if args.lark_command == "push":
        try:
            larkd.push(limit=args.limit, force=args.force, dry=args.dry_run)
        except larkd.NotConfigured as exc:
            print(str(exc))
            return 2
        return 0

    if args.lark_command in ("listen", "serve", "refresh"):
        return larkd.main(["listen" if args.lark_command == "serve" else args.lark_command])

    if args.lark_command == "status":
        lark_cfg = cfg.get("lark", {})
        configured = bool(lark_cfg.get("app_id")) and bool(lark_cfg.get("app_secret_cmd"))
        print(i18n.t("lark.status.configured" if configured else "lark.status.not_configured"))
        from . import db as db_mod

        conn = db_mod.connect(data_dir)
        pending = conn.execute("SELECT COUNT(*) AS n FROM lark_pending WHERE state='open'").fetchone()["n"]
        cards = conn.execute("SELECT COUNT(*) AS n FROM lark_cards").fetchone()["n"]
        conn.close()
        print(i18n.t("lark.status.pending", n=pending))
        print(i18n.t("lark.status.cards", n=cards))
        return 0

    print(larkd.__doc__)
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


def _check_tz_marker(args: argparse.Namespace) -> None:
    """Marks a new data directory with its time zone; on old unmarked data, one stderr line per command."""
    try:
        cfg = config_mod.load()
        warning = config_mod.check_tz_marker(paths_mod.resolve_data_dir(getattr(args, "data", None), cfg), cfg)
    except Exception:  # noqa: BLE001 - a broken config is reported by the command itself
        return
    if warning:
        print(warning, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        # engine pass-through commands take their own flags (dbox auto 3 --dry --full)
        if args.command == "auto" or args.command in {name for name, _zh, _en in _ITEM_COMMANDS}:
            args.rest = [*args.rest, *unknown]
        else:
            parser.error(i18n.tr("不认识的参数：", "unrecognized arguments: ") + " ".join(unknown))

    if args.command != "init":
        _check_tz_marker(args)
    if args.command in (None, "tui"):
        return cmd_tui(args)
    if args.command == "add":
        return cmd_add(args)
    if args.command == "list":
        return cmd_list(args)
    if args.command == "run":
        return cmd_run(args)
    if args.command == "exec-run":
        return cmd_exec_run(args)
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
    if args.command in ("cron", "autocron", "cost"):
        return _core(args, [args.command])
    if args.command == "auto":
        return _core(args, ["auto", *args.rest])
    if args.command == "push":
        return cmd_push(args)
    if args.command == "engine":
        return cmd_engine(args)
    if args.command == "held":
        return cmd_held(args)
    if args.command in {name for name, _zh, _en in _ITEM_COMMANDS}:
        return _core(args, [args.command, *args.rest])
    if args.command == "lark":
        return cmd_lark(args)

    print(i18n.t("cli.not_implemented"))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
