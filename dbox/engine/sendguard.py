"""决策箱的「发消息防重复」：按收件对象记账，同样的话不重复发；同一对象 2 小时内别的执行
已经发过，要先确认再发（两次并发执行差点给同一个人重发同一条消息之后加的）。

两种用法：
  1) dbox 进程内（以我的身份回复）：check() → reserve() → settle()
  2) agent 执行时的 Claude Code hook（先过 postgate：对外发出的命令一律暂存给我审，不在这里发）（PreToolUse / PostToolUse，Bash）：
       python -m dbox.engine.sendguard hook pre|post   stdin=hook JSON；拦下时 exit 2，理由写 stderr 反馈给 agent
     执行进程带 DBOX_RUN_ID / DBOX_ITEM / DBOX_DATA_DIR 环境变量；不在执行里（没有 DBOX_RUN_ID）不管。
"""
import hashlib
import io
import json
import os
import re
import shlex
import sqlite3
import sys
import time

from . import conf
from .conf import S, ensure
SAME_TEXT_S = 24 * 3600          # 同一对象、同样内容：24 小时内不再发
RECENT_S = 2 * 3600              # 同一对象：2 小时内别的执行发过 → 要确认
PENDING_S = 600                  # 发送中（还没确认成功）的预占，10 分钟后作废
CONFIRM_S = 600                  # 我在界面/卡片里被「最近发过」拦下后，10 分钟内再选同一条就算确认
AGAIN = 'DBOX_SEND_AGAIN=1'
# 闸本身出错时用来判断「像不像外发」的粗略特征（engine/postgate.py 细分）
OUTWARD_HINT = re.compile(r'lark-cli|dbox_web|\bgh\s+(pr|issue|api|release)\b|atlassian\.net|api\.github\.com|open\.(larksuite\.com|feishu\.cn)|mcp__', re.I)


def _conn():
    ensure()
    c = sqlite3.connect(S.agent_db, timeout=15)
    c.execute("""CREATE TABLE IF NOT EXISTS sends (
        id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, target TEXT NOT NULL, h TEXT,
        text TEXT, item TEXT, run TEXT, via TEXT, state TEXT NOT NULL, tool_use_id TEXT)""")
    c.execute('CREATE INDEX IF NOT EXISTS sends_target ON sends(target, at)')
    return c


def norm(text):
    t = re.sub(r'<at[^>]*>([^<]*)</at>', r'@\1', text or '')
    return re.sub(r'[\s　，。,.!！?？:：;；、"“”\'‘’*`_~-]+', '', t).lower()


def text_hash(text):
    n = norm(text)
    return hashlib.sha1(n.encode()).hexdigest()[:16] if n else None


def _who(row):
    run, item, via = row['run'], row['item'], row['via']
    if run:
        return f"{item or ''} 的 run {run}".strip()
    return f"{item or ''} {via or '决策箱'}".strip()


def check(target, text, item=None, run=None, again=False, now=None):
    """返回 (可以发, 理由)。text 为 None 表示读不出正文（只按「最近发过」判断）。"""
    ok, why, _kind, _row = check_ex(target, text, item, run, again, now)
    return ok, why


def check_ex(target, text, item=None, run=None, again=False, now=None):
    """同 check，另返回拦下的类别和那条记录：kind='same'（同样内容，硬拦）/'recent'（别的执行刚发过，可确认后再发）。"""
    now = time.time() if now is None else now
    h = text_hash(text) if text is not None else None
    with _conn() as c:
        c.row_factory = sqlite3.Row
        c.execute("DELETE FROM sends WHERE state='pending' AND at<?", (now - PENDING_S,))
        c.execute("DELETE FROM sends WHERE state='blocked' AND at<?", (now - SAME_TEXT_S,))
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM sends WHERE target=? AND at>=? AND state!='blocked' ORDER BY at DESC",
            (target, now - SAME_TEXT_S))]
    for r_ in rows:
        if h and r_['h'] == h:
            when = conf.stamp(r_['at'], '%m-%d %H:%M')
            return False, (f"同样的内容 {when} 已由 {_who(r_)} 发给这个对象（{target}），没有再发。"
                           "如果对方确实没收到，先在会话里核实。"), 'same', r_
    if again:
        return True, '', '', None
    for r_ in rows:
        if r_['at'] < now - RECENT_S:
            break
        if run is not None and str(r_['run'] or '') == str(run):
            continue                     # 同一次执行里连发几条是正常的
        if run is None and not r_['run']:
            continue                     # 我自己在决策箱里连着回，不拦
        when = conf.stamp(r_['at'], '%H:%M')
        return False, (f"{when} {_who(r_)} 刚给这个对象（{target}）发过：「{(r_['text'] or '')[:120]}」。"
                       f"先确认这条不是重复（看会话里已经发了什么）；确需再发，在命令最前面加 {AGAIN} 再执行。"), 'recent', r_
    return True, '', '', None


def mark_blocked(target, text, item=None, now=None):
    """记下「我选的这条被『最近发过』拦下了」，CONFIRM_S 内再选同一条就当我确认过。不算发过，不参与防重判断。"""
    now = time.time() if now is None else now
    with _conn() as c:
        c.execute("INSERT INTO sends(at, target, h, text, item, state) VALUES (?,?,?,?,?, 'blocked')",
                  (now, target, text_hash(text) if text is not None else None, (text or '')[:500], item))


def confirmed(target, text, now=None, within=CONFIRM_S):
    """同一对象、同样内容 within 秒内被拦过一次 → 这次重选算确认。读不出正文的不算。"""
    if text is None:
        return False
    now = time.time() if now is None else now
    with _conn() as c:
        return c.execute("SELECT 1 FROM sends WHERE target=? AND h=? AND state='blocked' AND at>=? LIMIT 1",
                         (target, text_hash(text), now - within)).fetchone() is not None


RETRY_S = 30 * 60   # 「上次执行发出后中断、你重试」的窗口；更早的同文不当成这次的回复


def sent_before(target, text, now=None, within=RETRY_S):
    """同一对象 within 秒内（默认 30 分钟）已确认发出（state=sent）的同文那条，没有返回 None。
    给「执行一个选项」用：上次执行发出了回复却在后面的步骤中断，重试时这条回复算已完成。"""
    if text is None:
        return None
    now = time.time() if now is None else now
    with _conn() as c:
        c.row_factory = sqlite3.Row
        r_ = c.execute("SELECT * FROM sends WHERE target=? AND h=? AND state='sent' AND at>=? ORDER BY at DESC LIMIT 1",
                       (target, text_hash(text), now - within)).fetchone()
    return dict(r_) if r_ else None


def reserve(target, text, item=None, run=None, via=None, tool_use_id=None, now=None):
    now = time.time() if now is None else now
    with _conn() as c:
        return c.execute('INSERT INTO sends(at, target, h, text, item, run, via, state, tool_use_id) VALUES (?,?,?,?,?,?,?,?,?)',
                         (now, target, text_hash(text) if text is not None else None, (text or '')[:500],
                          item, None if run is None else str(run), via, 'pending', tool_use_id)).lastrowid


def settle(row_id, ok):
    with _conn() as c:
        if ok:
            c.execute("UPDATE sends SET state='sent' WHERE id=?", (row_id,))
        else:
            c.execute('DELETE FROM sends WHERE id=?', (row_id,))


# ---------- 从 agent 的 Bash 命令里认出「发消息」 ----------

_FILE_SUB = re.compile(r'^\$\(\s*cat\s+([^\s)]+)\s*\)$')


def _arg_text(v):
    """--text "$(cat /tmp/x)" 这种读文件的，去读文件；其它命令替换读不出来就返回 None。"""
    m = _FILE_SUB.match(v.strip())
    if m:
        try:
            return open(os.path.expanduser(m.group(1)), encoding='utf-8', errors='replace').read()
        except OSError:
            return None
    if '$(' in v or '`' in v:
        return None
    return v


def parse_sends(command):
    """返回 [(target, text 或 None, via)]。认不出的命令返回 []（不拦）。"""
    out = []
    try:
        toks = shlex.split(command, posix=True)
    except ValueError:
        toks = command.split()
    lark_names = _lark_cli_names()
    for i, t in enumerate(toks):
        base = os.path.basename(t)
        if (base in lark_names or t in lark_names) and i + 2 < len(toks) and toks[i + 1] == 'im' and toks[i + 2] in ('+messages-send', '+messages-reply'):
            opts, j = {}, i + 3
            while j < len(toks) and toks[j] not in ('&&', '||', ';', '|'):
                k = toks[j]
                if k.startswith('--') and '=' in k:
                    a, b = k.split('=', 1)
                    opts[a] = b
                elif k.startswith('--') and j + 1 < len(toks) and not toks[j + 1].startswith('--'):
                    opts[k] = toks[j + 1]
                    j += 1
                elif k.startswith('--'):
                    opts[k] = True
                j += 1
            if opts.get('--dry-run'):
                continue
            tgt = (('chat:' + opts['--chat-id']) if isinstance(opts.get('--chat-id'), str) else
                   ('user:' + opts['--user-id']) if isinstance(opts.get('--user-id'), str) else
                   ('msg:' + opts['--message-id']) if isinstance(opts.get('--message-id'), str) else None)
            if not tgt:
                continue
            raw = next((opts[k] for k in ('--text', '--markdown', '--content') if isinstance(opts.get(k), str)), None)
            text = _arg_text(raw) if raw is not None else None
            out.append((tgt, text, 'lark-cli'))
        elif base in _web_plugin_names() and i + 2 < len(toks) and toks[i + 1] == 'send':
            out.append(('web:' + toks[i + 2], toks[i + 3] if i + 3 < len(toks) else None, 'web'))
    return out


def _names_helper(raw):
    """闸出错时的兜底判断：hook 输入里是否出现 `[send] apply_helpers` 配的工单脚本名（配置本身坏了就当没有）。"""
    try:
        return any(h in raw for h in ensure().apply_helpers)
    except Exception:  # noqa: BLE001
        return False


def _lark_cli_names():
    """认作 lark-cli 的命令名：默认的 lark-cli，加上 [lark] cli 配的那个（完整路径和文件名都认）。"""
    cli = ensure().lark_cli
    return {'lark-cli', cli, os.path.basename(cli)} - {''}


def _web_plugin_names():
    """`[send] web_plugin` 命令里的脚本名：agent 直接调它的 `send <会话> <正文>` 时也记账。"""
    ensure()
    try:
        toks = shlex.split(S.web_plugin)
    except ValueError:
        toks = S.web_plugin.split()
    return {os.path.basename(t) for t in toks if t and not t.startswith('-')} - {'python', 'python3', os.path.basename(sys.executable)}


def _hook(stage):
    try:
        ev = json.load(sys.stdin)
    except ValueError:
        return 0
    run, item = os.environ.get('DBOX_RUN_ID'), os.environ.get('DBOX_ITEM')
    if run and stage == 'pre' and str(ev.get('tool_name') or '').startswith('mcp__'):
        from . import postgate          # MCP 工具对外写入（Lark/Jira/GitHub/网页点按）一律拒，改用可暂存的命令
        msg = postgate.gate_tool(ev['tool_name'], ev.get('tool_input') or {}, item, run)
        if msg:
            print(msg, file=sys.stderr)
            return 2
        return 0
    if not run or ev.get('tool_name') != 'Bash':
        return 0
    cmd = (ev.get('tool_input') or {}).get('command') or ''
    tuid = ev.get('tool_use_id') or ''
    if stage == 'pre':
        # 外发先审（engine/postgate.py）：对外发出的命令不执行，原样暂存给我审；脚本里外发、禁开话题的群直接拒
        from . import postgate
        msg = postgate.gate(cmd, item, run, ev.get('cwd') or os.getcwd())
        if msg:
            print(msg, file=sys.stderr)
            return 2
        sends = parse_sends(cmd)
        if not sends:
            return 0
        again = AGAIN in cmd
        for tgt, text, via in sends:
            ok, why = check(tgt, text, item, run, again)
            if not ok:
                print('决策箱防重复发送拦下了这条命令：' + why, file=sys.stderr)
                return 2
        for tgt, text, via in sends:
            reserve(tgt, text, item, run, via, tuid)
        return 0
    # post：按结果把预占改成已发 / 删掉
    resp = ev.get('tool_response')
    out = json.dumps(resp, ensure_ascii=False) if not isinstance(resp, str) else resp
    ok = bool(re.search(r'\\?"ok\\?":\s*true', out) or 'om_' in out or '(True,' in out)
    with _conn() as c:
        ids = [r[0] for r in c.execute("SELECT id FROM sends WHERE tool_use_id=? AND state='pending'", (tuid,))]
    for rid in ids:
        settle(rid, ok)
    return 0


def hook_settings():
    """给 claude --settings 用的 hooks 片段：用当前这个 Python 跑本模块，数据目录经 DBOX_DATA_DIR 传下去。"""
    ensure()
    py, box, root = shlex.quote(sys.executable), shlex.quote(S.box), shlex.quote(S.pkg_root)
    cmd = f'DBOX_DATA_DIR={box} PYTHONPATH={root} {py} -m dbox.engine.sendguard hook'
    return {'hooks': {
        'PreToolUse': [{'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': cmd + ' pre'}]},
                       {'matcher': 'mcp__.*', 'hooks': [{'type': 'command', 'command': cmd + ' pre'}]}],
        'PostToolUse': [{'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': cmd + ' post'}]}],
    }}


def main(argv=None):
    a = sys.argv[1:] if argv is None else argv
    if a[:1] == ['hook']:
        stage = a[1] if len(a) > 1 else 'pre'
        if stage != 'pre':
            return _hook(stage)
        # 闸出错时不能放行：hook 非 2 的退出码 Claude Code 当成「没拦」，外发会直接发出去。
        # 先把 stdin 读下来，出异常时看命令像不像外发，像就拦（fail closed）。
        raw = sys.stdin.read()
        sys.stdin = io.StringIO(raw)
        try:
            return _hook(stage)
        except Exception as e:  # noqa: BLE001
            if os.environ.get('DBOX_RUN_ID') and (OUTWARD_HINT.search(raw) or _names_helper(raw)):
                print(f'决策箱外发审阅闸出错（{type(e).__name__}: {e}），这条看起来是对外发出的命令，按规则不执行。'
                      '改用一条直接的 lark-cli / gh / curl 命令重试；仍出错就写进报告。', file=sys.stderr)
                return 2
            return 0
    print(__doc__)
    return 0


if __name__ == '__main__':
    sys.exit(main())
