"""决策箱引擎核心：在终端里跟进「该我处理 / 等对方回复」的事项。

数据：<数据目录>/items.json（`--data` / `DBOX_DATA_DIR` / config `data_dir` / XDG，见 dbox/paths.py）。
刷新：dbox refresh（只读：Lark 话题/私聊、邮件、Lark 任务、GitHub PR、Jira、Claude 会话），
定时任务跑 dbox autocron 时顺带刷新一次。谁是「我」、群和应用 id、凭证命令都来自 config.toml（engine/conf.py）。
"""
import fcntl
import html
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta

from .conf import S, ensure, is_me, iso, msg_time, stamp, tz


STATUS_LABEL = {'todo': '轮到我', 'waiting': '等对方', 'snoozed': '暂缓', 'done': '已关闭', 'archived': '归档'}
PRI_ORDER = {'P0': 0, 'P1': 1, 'P2': 2}
TTY = sys.stdout.isatty()


def c(s, code):
    return f'\033[{code}m{s}\033[0m' if TTY else s


def now():
    return datetime.now(tz())


def ts():
    return now().strftime('%Y-%m-%d %H:%M')


@contextmanager
def locked(timeout=None):
    """写锁。timeout=None 一直等；给了秒数就等这么久，拿不到抛 TimeoutError
    （界面用它来避免被后台刷新/执行的长事务卡死）。"""
    ensure()
    os.makedirs(S.box, exist_ok=True)
    with open(S.lock, 'w') as lf:
        if timeout is None:
            fcntl.flock(lf, fcntl.LOCK_EX)
        else:
            deadline = time.time() + timeout
            while True:
                try:
                    fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.time() >= deadline:
                        raise TimeoutError('决策箱正被后台任务写入')
                    time.sleep(0.2)
        try:
            yield
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def load():
    ensure()
    try:
        with open(S.data) as f:
            return json.load(f)
    except FileNotFoundError:
        return {'items': []}


def save(db):
    ensure()
    if S.no_save:
        return                 # 演练（--dry-run）：只在内存里改，不落盘
    os.makedirs(S.box, exist_ok=True)
    tmp = S.data + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(db, f, ensure_ascii=False, indent=1)
    os.replace(tmp, S.data)


def find(db, iid):
    iid = iid.upper()
    if re.fullmatch(r'\d+', iid):
        iid = f'D{int(iid):02d}'
    for it in db['items']:
        if it['id'] == iid:
            return it
    sys.exit(f'找不到事项 {iid}')


def clean(s):
    s = re.sub(r'<[^>]+>', ' ', s or '')
    s = html.unescape(s)
    return re.sub(r'\s+', ' ', s).strip()


def run(args, timeout=60):
    try:
        r = subprocess.run(args, capture_output=True, text=True, env=ensure().env(), timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return None, str(e)
    if r.returncode != 0:
        d = jload(r.stderr) or jload(r.stdout) or {}
        e = d.get('error') if isinstance(d, dict) else None
        if isinstance(e, dict) and (e.get('code') or e.get('message')):
            # lark-cli 的错误 JSON 尾部是升级提示，截尾 300 字会把真正的报错截掉
            return None, f"{e.get('code', '')} {e.get('message', '')}".strip()[:300]
        return None, (r.stderr or r.stdout)[-300:]
    return r.stdout, None


def jload(out):
    """lark-cli 偶尔会在 JSON 前多打一行 tip:，从第一个 { 开始解析。"""
    i = (out or '').find('{')
    if i < 0:
        return None
    try:
        return json.loads(out[i:])
    except Exception:  # noqa: BLE001
        return None


def lark_json(args):
    out, err = run([S.lark_cli, 'im'] + args + ['--as', 'user', '--no-reactions'])
    if err:
        return None, err
    try:
        d = json.loads(out)
    except Exception:  # noqa: BLE001
        return None, '无法解析 lark-cli 输出'
    if not d.get('ok'):
        return None, str(d.get('error'))[:300]
    data = d.get('data') or {}
    return data.get('messages') or data.get('items') or [], None


# [me] lark_cli_open_id 为空时认不出哪条 Lark 消息是我发的：我自己的消息会被当成对方的回复、把事项叫醒。
# 这时 Lark 发现与按 Lark 消息叫醒都不做，明确说出缺什么；别的来源照常（finding 5）。
LARK_ME_MISSING = '请配置 [me] lark_cli_open_id 或运行 dbox lark whoami --save'
LARK_ME_WARNING = f'⚠ 认不出你在 Lark 上的身份，本次没做 Lark 发现、也没按 Lark 消息叫醒事项：{LARK_ME_MISSING}'
SOURCE_ERRORS = {}      # 本轮刷新里因配置缺失没刷的数据源 → 原因（只记录，不改退出码）


class LarkMeMissing(RuntimeError):
    pass


def lark_me_missing():
    """Lark 在用（lark-cli 找得到）但 [me] lark_cli_open_id 没配。"""
    return not ensure().me_cli_id and bool(shutil.which(S.lark_cli))


def _report_source_error(src, msg):
    SOURCE_ERRORS.setdefault(src, msg)


# 「点名我」：@我，或开头直接称呼我（「Ada，…」「Ada Wu 我在…」「Hi Ada,」）——名字来自 [me] aliases。
# 只认同事（人）发的；机器人卡片（审批、记录变更、每日汇总里顺带 @ 一串人）不算。
# 分拣时这类消息不许判 none（见 agent.ROUTE_SYSTEM 规则 4a 与 _route_one 兜底）。
def names_kan(m):
    s = m.get('sender') or {}
    me = ensure().me_cli_id
    if (me and s.get('id') == me) or s.get('sender_type') != 'user':
        return False
    raw = m.get('content') or ''
    return bool((me and any(x.get('id') == me for x in (m.get('mentions') or [])))
                or S.me_at_re.search(raw) or S.me_address_re.match(clean(raw)))


def _sent_by_me(m):
    me = ensure().me_cli_id
    return bool(me) and (m.get('sender') or {}).get('id') == me


def msg_brief(m):
    s = m.get('sender') or {}
    mine = _sent_by_me(m)
    who = S.me_name if mine else (s.get('name') or s.get('sender_type') or '?')
    return {'id': m.get('message_id'), 'time': m.get('create_time'), 'who': who,
            'kan': mine, 'named': names_kan(m), 'text': clean(m.get('content'))[:3000]}


# ---------- 各类 watch 的检查 ----------

def check_lark_thread(w):
    msgs, err = lark_json(['+threads-messages-list', '--thread', w['thread'], '--sort', 'desc', '--page-size', '20'])
    if err:
        return None, err
    msgs = [msg_brief(m) for m in msgs if not m.get('deleted')]   # 撤回的消息既不能回复，也不算你回过
    msgs.sort(key=lambda m: m['time'] or '')
    return msgs, None


def check_lark_chat(w):
    start = w.get('since') or (now() - timedelta(days=3)).isoformat(timespec='seconds')
    msgs, err = lark_json(['+chat-messages-list', '--chat-id', w['chat'], '--start', start, '--sort', 'desc', '--page-size', '30'])
    if err:
        return None, err
    out = []
    for m in msgs:
        if m.get('deleted'):
            continue
        b = msg_brief(m)
        frm = w.get('from')
        if frm and not is_me(b) and b['who'] not in frm:
            continue
        out.append(b)
    out.sort(key=lambda m: m['time'] or '')
    return out, None


def lark_snapshot(msgs, w):
    last = msgs[-1] if msgs else None
    last_other = next((m for m in reversed(msgs) if not is_me(m)), None)
    last_kan = next((m for m in reversed(msgs) if is_me(m)), None)
    ball = bool(last_other and (not last_kan or last_other['time'] > last_kan['time']))
    fp = last['id'] if last else ''
    summary = '无消息'
    if last:
        summary = f"最新 {last['time'][5:]} {last['who']}：{last['text'][:80]}"
        if ball:
            summary += '（对方在等你回）'   # 存进 JSON，不能带终端颜色码
    return {'fp': fp, 'summary': summary, 'ball_in_my_court': ball,
            'recent': msgs[-5:], 'kind': 'lark'}


def check_gh_pr(w):
    out, err = run([S.gh_cli, 'pr', 'view', str(w['number']), '-R', w['repo'], '--json',
                    'state,isDraft,headRefOid,reviewDecision,reviews,mergedAt,title'])
    if err:
        return None, err
    d = json.loads(out)
    mine = [r for r in d.get('reviews') or [] if (r.get('author') or {}).get('login') == S.github_user
            and r.get('state') not in ('DISMISSED', 'PENDING')]
    head = (d.get('headRefOid') or '')[:8]
    last_mine = (mine[-1].get('commit') or {}).get('oid', '')[:8] if mine else ''
    stale = d['state'] == 'OPEN' and last_mine != head
    summary = f"{d['state']}{' 草稿' if d.get('isDraft') else ''} 决定={d.get('reviewDecision') or '-'} 头={head}"
    if d['state'] == 'OPEN':
        summary += f" 你的评审={'对应当前提交' if not stale else ('落后于当前提交' if last_mine else '还没有')}"
    return {'fp': f"{d['state']}|{head}|{d.get('reviewDecision')}|{len(d.get('reviews') or [])}",
            'summary': summary, 'closed_hint': d['state'] in ('MERGED', 'CLOSED'),
            # PR 合并或关闭了，等它的事项就轮到你确认收尾
            'ball_in_my_court': (stale and w.get('review', False)) or d['state'] in ('MERGED', 'CLOSED'),
            'kind': 'gh'}, None


_JIRA_AUTH = None


def jira_auth():
    global _JIRA_AUTH
    if _JIRA_AUTH is None:
        st = ensure()
        u, t = st.secret(st.jira_user_cmd), st.secret(st.jira_token_cmd)
        _JIRA_AUTH = (u, t) if (u and t) else ('', '')
    return _JIRA_AUTH


def check_jira(w):
    if not ensure().jira_base:
        return None, '没有配置 Jira 地址（[jira] base_url）'
    u, t = jira_auth()
    if not u:
        return None, f'取不到 Jira 凭证（[jira] user_cmd / token_cmd：{S.jira_user_cmd} / {S.jira_token_cmd}）'
    out, err = run(['curl', '-s', '-m', '30', '-u', f'{u}:{t}',
                    f"{S.jira_base}/rest/api/3/issue/{w['key']}?fields=status,assignee,updated"])
    if err:
        return None, err
    try:
        f = json.loads(out)['fields']
    except Exception:  # noqa: BLE001
        return None, 'Jira 返回异常'
    st = f['status']['name']
    who = (f.get('assignee') or {}).get('displayName') or '未指派'
    return {'fp': f"{st}|{who}", 'summary': f"{w['key']} {st}（{who}）",
            'closed_hint': st.lower() in ('done', 'released', "won't fix", 'closed', 'cancelled'),
            'kind': 'jira'}, None


def check_mail_thread(w):
    out, err = run([S.lark_cli, 'mail', '+thread', '--thread-id', w['thread'], '--html=false', '--as', 'user'])
    if err:
        return None, err
    d = (jload(out) or {}).get('data')
    if not d:
        return None, '无法解析邮件会话'
    ms = sorted(d.get('messages') or [], key=lambda m: int(m.get('internal_date') or 0))
    recent = []
    for m in ms[-5:]:
        frm = m.get('head_from') or {}
        who = frm.get('name') or frm.get('mail_address') or '?'
        mine = m.get('folder_id') in ('SENT', 'DRAFT')
        t = datetime.fromtimestamp(int(m.get('internal_date') or 0) / 1000, tz()).strftime('%Y-%m-%d %H:%M')
        body = m.get('body_plain_text') or m.get('body_preview') or ''
        # 去掉回信里引用的原文，只留这封新写的部分
        body = re.split(r'发件人[:：]|\nFrom:\s|-{3,}\s*Original Message|On [^\n]{5,80} wrote:|在 [^\n]{5,80}写道', body, maxsplit=1)[0]
        cc = ', '.join(x.get('mail_address', '') for x in (m.get('cc') or []) if isinstance(x, dict))
        recent.append({'id': m.get('message_id'), 'time': t, 'who': S.me_name if mine else who, 'kan': mine,
                       'text': f"[{m.get('subject', '')}]" + (f"（抄送 {cc}）" if cc else '') + ' ' + clean(body)[:3000]})
    last = recent[-1] if recent else None
    ball = bool(last and not is_me(last))
    summary = f"{len(ms)} 封；最新 {last['time'][5:]} {last['who']}" if last else '无邮件'
    return {'fp': f"{len(ms)}|{last['id'] if last else ''}", 'summary': summary + ('（对方已回信）' if ball else ''),
            'ball_in_my_court': ball, 'recent': recent, 'kind': 'mail'}, None


def check_lark_task(w):
    """分配给我的 Lark 任务：跟它的完成状态和截止日，完成了就提示「外部已关」。"""
    out, err = run([S.lark_cli, 'task', 'tasks', 'get', '--params',
                    json.dumps({'task_guid': w['guid']}), '--as', 'user'])
    if err:
        return None, err
    t = ((jload(out) or {}).get('data') or {}).get('task')
    if not t:
        return None, '取不到 Lark 任务'
    done = (t.get('completed_at') or '0') not in ('0', '', None)
    due = ((t.get('due') or {}).get('timestamp') or '0')
    due_s = datetime.fromtimestamp(int(due) / 1000, tz()).strftime('%m-%d') if due not in ('0', '', None) else ''
    return {'fp': f"{t.get('completed_at')}|{due}|{clean(t.get('summary'))[:60]}",
            'summary': ('已完成' if done else '未完成') + (f"，截止 {due_s}" if due_s else '') + f"：{clean(t.get('summary'))[:60]}",
            'closed_hint': done, 'kind': 'task'}, None


def check(w):
    t = w['type']
    if t == 'mail_thread':
        return check_mail_thread(w)
    if t == 'lark_task':
        return check_lark_task(w)
    if t == 'lark_thread':
        msgs, err = check_lark_thread(w)
        return (lark_snapshot(msgs, w), None) if msgs is not None else (None, err)
    if t == 'gh_pr':
        return check_gh_pr(w)
    if t == 'jira':
        return check_jira(w)
    if t == 'claude_session':
        return check_claude_session(w)
    return _plugin_check(w)


def _plugin_check(w):
    """内置 7 类之外的跟踪类型交给 watchers 插件（dbox/watchers，可在本机注册新类型）。"""
    from .. import watchers as wmod
    from ..models import Watch
    plug = wmod.get(w.get('type'))
    if not plug:
        return None, f"未知 watch 类型 {w.get('type')}"
    try:
        st = plug.fetch(Watch.from_dict(w), ensure().cfg)
    except Exception as e:  # noqa: BLE001  一个跟踪点出错不能拖垮整轮刷新
        return None, f'{type(e).__name__}: {e}'[:200]
    if st.error:
        return None, st.error
    return {'fp': st.fingerprint, 'summary': st.summary, 'ball_in_my_court': st.ball_in_my_court,
            'recent': list(st.recent or []), 'closed_hint': st.closed_hint, 'kind': w.get('type')}, None


def watch_label(w):
    t = w['type']
    if t == 'lark_thread':
        return f"Lark 话题 {w.get('label') or w['thread']}"
    if t == 'lark_chat':
        return f"Lark 会话 {w.get('label') or w['chat']}"
    if t == 'gh_pr':
        return f"{w['repo'].split('/')[-1]}#{w['number']}"
    if t == 'mail_thread':
        return f"邮件 {w.get('label') or w['thread'][:12]}"
    if t == 'lark_task':
        return f"Lark 任务 {w.get('label') or w['guid'][:8]}"
    if t == 'claude_session':
        return f"Claude 会话 {w.get('label') or w['sid'][:8]}"
    if t == 'jira':
        return f"Jira {w['key']}"
    from ..watchers import base as wbase
    return wbase.watch_label(t, w.get('label') or '')


def wkey(w):
    t = w['type']
    if t == 'lark_task':
        return w['guid']
    if t == 'claude_session':
        return w['sid']
    if t in ('lark_thread', 'mail_thread'):
        return w['thread']
    if t == 'lark_chat':
        return f"{w['chat']}|{','.join(w.get('from') or [])}|{w.get('since', '')}"
    if t == 'gh_pr':
        return f"{w['repo']}#{w['number']}"
    if t == 'jira' or 'key' in w:
        return w['key']
    from .. import watchers as wmod
    from ..models import Watch
    plug = wmod.get(t)
    return plug.key(Watch.from_dict(w)) if plug else json.dumps(w, sort_keys=True, ensure_ascii=False)


def my_last_action(it):
    """你最后一次亲手处理这个事项的时间；比它早的消息你处理时已经看过（同 agent.my_last_action）。"""
    return load_agent().my_last_action(it)


def _apply_snap(it, k, w, snap, changed, prev_routed_ok=True):
    prev = it['watch_state'].get(k)
    snap['label'] = watch_label(w)
    snap['checked'] = ts()
    if prev is None or not prev.get('fp') or not prev_routed_ok:
        snap['baseline'] = True          # 首次（或换了分拣规则后第一次）只记基线，不算新动态
    elif prev.get('fp') != snap['fp']:
        it['unread'] = True
        it['changed_at'] = ts()
        if it['id'] not in changed:
            changed.append(it['id'])
        # 等对方 / 暂缓（不论谁暂缓的）：对方有新回复就回到「轮到我」（用户 12-09 定：有新更新就该回来）。
        # 共用会话的事项按分拣后只属于本事项的消息算（snap 已按事项过滤），不会被别的事叫醒。
        newest = max((msg_time(m.get('time')) for m in snap.get('recent') or [] if not is_me(m)), default='')
        # Claude 会话是你自己在做的事，它出了新回复不算「对方回了」（同一个会话曾反复把暂缓的事项叫醒）
        if it['status'] in ('waiting', 'snoozed') and snap.get('ball_in_my_court') \
                and w.get('type') != 'claude_session' \
                and not (newest and newest <= my_last_action(it)):     # PR/Jira 状态变化没有消息时间，照常转
            was = '等对方' if it['status'] == 'waiting' else '暂缓'
            it['status'] = 'todo'
            for x in ('snooze_by', 'snooze_until'):
                it.pop(x, None)
            it.setdefault('history', []).append(
                {'at': ts(), 'by': 'dbox', 'note': f"{snap['label']} 有新回复，{was} → 轮到我"})
    it['watch_state'][k] = snap


DISCOVER_HOURS = 26     # 每轮回看这么久；靠 routes 表去重，同一条消息只分拣一次
TASK_MAX_AGE_DAYS = 30  # 比这还老的未完成 Lark 任务不再往决策箱里捞
# 纯机器发的邮件不值得花钱分拣（GitHub PR 另有 gh_pr 跟踪）
# 本机还想忽略的发件人写在 [discover] mail_ignore（正则列表）
MAIL_BOTS = re.compile(r'no-?reply|donotreply|notifications@github\.com|forwarding-noreply|'
                       r'opsgenie@|@mailer\.', re.I)


def _mail_ignored(frm):
    ex = ensure().mail_ignore_re
    return bool(MAIL_BOTS.search(frm or '') or (ex and ex.search(frm or '')))


def _tracked_keys(db):
    """进行中事项已经挂着的跟踪点（这些地方常规刷新会处理，发现阶段跳过）。"""
    # 暂缓的事项现在也会被新回复叫醒（12-09），和进行中的一样由常规刷新处理。
    active = [it for it in db['items'] if it['status'] in ('todo', 'waiting', 'snoozed')]
    keys = set()
    for it in active:
        for w in it.get('watch') or []:
            # 历史 agent 记录曾误写进 watch；坏记录不能阻断整轮刷新。
            if not isinstance(w, dict) or not w.get('type'):
                continue
            keys.add((w['type'], str(wkey(w))))
    return keys


def _already_routed(ids):
    ids = [i for i in ids if i]
    if not ids:
        return set()
    ag = load_agent()
    with ag._routes_conn() as c:
        out = set()
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            q = ','.join('?' * len(chunk))
            out |= {r[0] for r in c.execute(f'SELECT message_id FROM routes WHERE message_id IN ({q})', chunk)}
        return out


def discover_mail(db, keys, quiet=False):
    """收件箱里最近 DISCOVER_HOURS 的来信，按会话分组。已挂 mail_thread 的会话和分拣过的邮件跳过。"""
    out, err = run([S.lark_cli, 'mail', '+triage', '--filter', json.dumps({'folder': 'INBOX'}),
                    '--max', '40', '--format', 'json', '--as', 'user'], timeout=90)
    if err or not (d := jload(out)):
        if not quiet:
            print(f"发现新邮件失败：{(err or '无法解析收件箱')[:120]}")
        return []
    cutoff = (now() - timedelta(hours=DISCOVER_HOURS)).strftime('%Y-%m-%d %H:%M')
    cand = [m for m in (d.get('messages') or [])
            if (m.get('date') or '') >= cutoff and not _mail_ignored(m.get('from'))
            and ('mail_thread', m.get('thread_id')) not in keys]
    routed = _already_routed([m.get('message_id') for m in cand])
    cand = [m for m in cand if m.get('message_id') not in routed][:12]
    if not cand:
        return []
    out2, err2 = run([S.lark_cli, 'mail', '+messages', '--message-ids', ','.join(m['message_id'] for m in cand),
                      '--html=false', '--as', 'user'], timeout=120)
    bodies = {m['message_id']: m for m in (((jload(out2) or {}).get('data') or {}).get('messages') or [])} if not err2 else {}
    groups = {}
    for m in cand:
        full = bodies.get(m['message_id']) or {}
        body = full.get('body_plain_text') or full.get('body_preview') or ''
        frm = full.get('head_from') or {}
        who = frm.get('name') or frm.get('mail_address') or (m.get('from') or '?').split('<')[0].strip() or '?'
        g = groups.setdefault(m['thread_id'], {
            'kind': 'mail', 'chat': 'mail', 'thread': m['thread_id'], 'guid': '',
            'label': f"邮件：{m.get('subject') or '（无主题）'}"[:60], 'link': '', 'msgs': {}})
        g['msgs'][m['message_id']] = {'id': m['message_id'], 'time': m.get('date') or ts(), 'who': who, 'kan': False,
                                      'text': f"[{m.get('subject', '')}] {clean(body)[:1500]}"}
    return list(groups.values())


def discover_tasks(db, keys, quiet=False):
    """分配给我的未完成 Lark 任务。已挂 lark_task 的任务和分拣过的跳过。"""
    out, err = run([S.lark_cli, 'task', '+get-my-tasks', '--complete=false', '--as', 'user'], timeout=90)
    if err or not (d := jload(out)):
        if not quiet:
            print(f"发现新任务失败：{(err or '无法解析任务列表')[:120]}")
        return []
    oldest = (now() - timedelta(days=TASK_MAX_AGE_DAYS)).strftime('%Y-%m-%d')
    cand = [t for t in ((d.get('data') or {}).get('items') or [])
            if (t.get('created_at') or '')[:10] >= oldest and ('lark_task', t.get('guid')) not in keys]
    routed = _already_routed([t.get('guid') for t in cand])
    groups = []
    for t in cand[:10]:
        if t['guid'] in routed:
            continue
        s = clean(t.get('summary'))
        groups.append({'kind': 'task', 'chat': 'task', 'thread': '', 'guid': t['guid'],
                       'label': f"Lark 任务：{s[:40]}", 'link': t.get('url') or '',
                       'msgs': {t['guid']: {'id': t['guid'], 'time': (t.get('created_at') or '').replace('T', ' ')[:16],
                                            'who': 'Lark 任务', 'kan': False,
                                            'text': s[:1500] + (f"（截止 {(t.get('due_at') or '')[:10]}）" if t.get('due_at') else '')}}})
    return groups


def discover_jira(db, keys, quiet=False):
    """别人建的、最近 26 小时内新建或刚分配给我的未完成 Jira 工单。已挂 jira 跟踪的和分拣过的跳过。"""
    if not (ensure().jira_base and S.jira_discover_jql):
        return []
    u, t = jira_auth()
    if not u:
        return []
    out, err = run(['curl', '-s', '-m', '30', '-u', f'{u}:{t}', '-H', 'Content-Type: application/json', '-X', 'POST',
                    f'{S.jira_base}/rest/api/3/search/jql', '-d',
                    json.dumps({'jql': S.jira_discover_jql, 'maxResults': 20,
                                'fields': ['summary', 'status', 'reporter', 'created', 'priority']})])
    try:
        issues = json.loads(out).get('issues') or [] if not err else []
    except ValueError:
        issues = []
    cand = [i for i in issues if ('jira', i['key']) not in keys]
    routed = _already_routed([i['key'] for i in cand])
    groups = []
    for i in cand:
        if i['key'] in routed:
            continue
        f = i['fields']
        who = (f.get('reporter') or {}).get('displayName') or 'Jira'
        text = (f"Jira 工单 {i['key']} 分配给了 {S.me_name}：{f.get('summary')}（状态 {(f.get('status') or {}).get('name')}，"
                f"优先级 {(f.get('priority') or {}).get('name')}，{who} 建）")
        groups.append({'kind': 'jira', 'chat': 'jira', 'thread': '', 'guid': i['key'],
                       'label': f"Jira {i['key']}：{(f.get('summary') or '')[:40]}",
                       'link': f"Jira {S.jira_base}/browse/{i['key']}",
                       'msgs': {i['key']: {'id': i['key'], 'time': (f.get('created') or '').replace('T', ' ')[:16],
                                           'who': who, 'kan': False, 'text': text}}})
    return groups


# 不当任务来源的会话（[lark] exclude_chats）：例如你和 dbox 机器人的私聊——那里是你给 dbox 下指令的地方
AT_ALL_RE = re.compile(r'\s*@(all|所有人)\b', re.I)

RECENT_CHATS = 20       # 补扫最近活跃的这么多个会话
RECENT_HOURS = 3        # 补扫只看这么久内的消息（更早的搜索索引早已跟上）


def _recent_chat_msgs():
    """最近活跃的私聊/群：[(chat_id, 会话信息, 消息列表)]。失败就返回空，不影响搜索那一路。"""
    from concurrent.futures import ThreadPoolExecutor
    out, err = run([S.lark_cli, 'im', '+chat-list', '--types', 'p2p,group', '--sort-type', 'ByActiveTimeDesc',
                    '--page-size', str(RECENT_CHATS), '--as', 'user'])
    if err:
        return []
    try:
        chats = (json.loads(out[out.index('{'):]).get('data') or {}).get('chats') or []
    except ValueError:
        return []
    start = (now() - timedelta(hours=RECENT_HOURS)).isoformat(timespec='seconds')

    def one(c):
        ms, e = lark_json(['+chat-messages-list', '--chat-id', c['chat_id'], '--start', start, '--sort', 'desc', '--page-size', '30'])
        return (c['chat_id'], c, ms or []) if not e else None
    with ThreadPoolExecutor(6) as ex:
        return [r for r in ex.map(one, [c for c in chats if c.get('chat_id')]) if r]


def discover_lark(db, keys, quiet=False):
    """@你 的消息 + 私聊里别人发来的消息，按话题/会话分组。"""
    if lark_me_missing():
        raise LarkMeMissing(LARK_ME_MISSING)
    start = (now() - timedelta(hours=DISCOVER_HOURS)).isoformat(timespec='seconds')
    found = {}
    passes = [['--is-at-me'], ['--chat-type', 'p2p', '--sender-type', 'user']]
    if ensure().search_query:
        passes.append(['--query', S.search_query, '--sender-type', 'user'])
    for extra in passes:
        by_name = '--query' in extra
        ms, err = lark_json(['+messages-search', *extra, '--start', start, '--page-all', '--page-limit', '10', '--page-size', '50'])
        if err:
            if not quiet:
                print(f'发现新消息失败：{err[:120]}')
            return []
        for m in ms:
            b = msg_brief(m)
            is_bot = (m.get('sender') or {}).get('sender_type') not in (None, 'user')
            named = bool(S.me_cli_id) and any(x.get('id') == S.me_cli_id for x in (m.get('mentions') or [])) and \
                (m.get('sender') or {}).get('name') not in ('Approval', '审批')   # 审批有自己的待办，不重复进箱
            if is_me(b) or not b['id'] or not m.get('chat_id') or (is_bot and not named) or m.get('chat_id') in S.exclude_chats:
                continue   # 机器人卡片（审批、CI 通知、@所有人）不进决策箱；但机器人点名 @我 的（如转述客服的追问）要进
            if by_name and (is_bot or not S.name_re.search(m.get('content') or '')):
                continue   # 群里没 @、但正文点了我的名（如「assigned to Ada」「Ada 哥」）也要进，由分拣判断是不是在找他
            b['_chat'], b['_thread'] = m['chat_id'], m.get('thread_id') or ''
            b['_label'] = m.get('chat_name') or (f"{b['who']} 私聊" if m.get('chat_type') == 'p2p' or '--chat-type' in extra else m['chat_id'])
            found[b['id']] = b
    # 搜索接口有索引延迟（新消息要几分钟才搜得到），手动刷新时刚到的私聊/@我会漏。
    # 补一路：按活跃时间取最近的会话，直接列消息，不依赖搜索索引。
    for chat, meta, ms in _recent_chat_msgs():
        for m in ms:
            b = msg_brief(m)
            s_ = m.get('sender') or {}
            is_bot = s_.get('sender_type') not in (None, 'user')
            named = bool(S.me_cli_id) and any(x.get('id') == S.me_cli_id for x in (m.get('mentions') or []))
            p2p = meta.get('chat_mode') == 'p2p'
            if is_me(b) or not b['id'] or b['id'] in found or chat in S.exclude_chats:
                continue
            at_all = not is_bot and bool(AT_ALL_RE.match(b['text'] or ''))   # 群里同事发的 @所有人 公告也收
            if not (p2p and not is_bot) and not at_all and not (named and s_.get('name') not in ('Approval', '审批')):
                continue
            b['_chat'], b['_thread'] = chat, m.get('thread_id') or ''
            b['_label'] = f"{b['who']} 私聊" if p2p else (meta.get('name') or chat)
            found[b['id']] = b
    if not found:
        return []
    w_threads = {k for t, k in keys if t == 'lark_thread'}
    w_chats = {k for t, k in keys if t == 'lark_chat'}
    routed = _already_routed(list(found))
    groups = {}
    for b in found.values():
        if b['id'] in routed or b['_thread'] in w_threads or b['_chat'] in w_chats:
            continue
        groups.setdefault((b['_chat'], b['_thread']), []).append(b)
    out = []
    for (chat, thread), bs in sorted(groups.items(), key=lambda kv: max(b['time'] for b in kv[1]), reverse=True)[:15]:
        if thread:
            ctx, err = check_lark_thread({'thread': thread})
        else:
            t0 = datetime.strptime(min(b['time'] for b in bs), '%Y-%m-%d %H:%M') - timedelta(hours=6)
            ctx, err = check_lark_chat({'chat': chat, 'since': iso(t0.strftime('%Y-%m-%d %H:%M'))})
        msgs = {m['id']: m for m in (ctx or [])[-25:]} if not err else {}
        for b in bs:
            msgs.setdefault(b['id'], {k: v for k, v in b.items() if not k.startswith('_')})
        out.append({'kind': 'lark', 'chat': chat, 'thread': thread, 'guid': '',
                    'label': bs[0]['_label'], 'link': '', 'msgs': msgs})
    return out


# ---------- Claude 会话（只看正在运行的；私密会话不看） ----------
SESSION_TAIL_BYTES = 3 * 1024 * 1024


def _session_project_dir(cwd):
    return os.path.join(S.claude_home, 'projects', re.sub(r'[^A-Za-z0-9]', '-', cwd))


def active_claude_sessions():
    """正在运行的交互式 Claude 会话：[{sid, cwd, path, pid}]。
    排除：脚本调用（--print/-p）、配置目录不是 [claude] home 的（另一套私密配置目录）、
    工作目录在 [claude] private_dirs 下的。"""
    ensure()
    out, _ = run(['ps', '-axo', 'pid=,command='], timeout=20)
    seen, res = set(), []
    for line in (out or '').splitlines():
        pid, _, cmd = line.strip().partition(' ')
        if not re.search(r'claude-code/bin/claude\.exe|claude-agent-sdk[^ ]*/claude( |$)|(^|/)claude( |$)', cmd):
            continue
        if re.search(r'(^| )(--print|-p)( |$)', cmd) or 'dbox' in cmd:
            continue
        env_out, _ = run(['ps', 'eww', '-o', 'command=', '-p', pid], timeout=10)
        m = re.search(r'CLAUDE_CONFIG_DIR=(\S+)', env_out or '')
        cfg = os.path.realpath(os.path.expanduser(m.group(1))) if m else os.path.realpath(S.claude_home)
        if cfg != os.path.realpath(S.claude_home):
            continue                                   # 私密方式启动（另一套配置目录），不看
        lo, _ = run(['/usr/sbin/lsof', '-a', '-p', pid, '-d', 'cwd', '-Fn'], timeout=10)   # dbox 的 PATH 里没有 /usr/sbin
        cwd = next((x[1:] for x in (lo or '').splitlines() if x.startswith('n')), '')
        if not cwd or any(os.path.realpath(cwd).startswith(os.path.realpath(d)) for d in S.private_dirs):
            continue
        sm = re.search(r'--(?:resume|session-id)[ =]([0-9a-f-]{36})', cmd)
        pdir = _session_project_dir(cwd)
        path = os.path.join(pdir, sm.group(1) + '.jsonl') if sm else None
        if not path or not os.path.exists(path):          # Happy 远程模式不带会话 ID：取这个目录下最近写过的会话
            try:
                cands = [os.path.join(pdir, f) for f in os.listdir(pdir) if f.endswith('.jsonl')]
            except OSError:
                cands = []
            cands = [c_ for c_ in cands if time.time() - os.path.getmtime(c_) < 3 * 86400]
            if not cands:
                continue
            path = max(cands, key=os.path.getmtime)
        sid = os.path.basename(path)[:-6]
        if sid in seen:
            continue
        seen.add(sid)
        res.append({'sid': sid, 'cwd': cwd, 'path': path, 'pid': pid})
    return res


def _session_tail(path):
    """读会话记录末尾：返回 (最近的文字消息列表, 会话标题)。跳过工具调用/结果、系统提示和命令回显。"""
    try:
        with open(path, 'rb') as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - SESSION_TAIL_BYTES))
            raw = f.read().decode('utf-8', 'replace').splitlines()[1:]
    except OSError:
        return [], ''
    msgs, title = [], ''
    for line in raw:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get('type') not in ('user', 'assistant') or d.get('isSidechain') or d.get('isMeta') or d.get('isApiErrorMessage'):
            continue
        content = (d.get('message') or {}).get('content')
        texts = []
        if isinstance(content, str):
            texts.append(content)
        for c_ in content if isinstance(content, list) else []:
            if not isinstance(c_, dict):
                continue
            if c_.get('type') == 'text':
                texts.append(c_.get('text') or '')
            elif c_.get('type') == 'tool_use' and 'change_title' in (c_.get('name') or ''):
                title = (c_.get('input') or {}).get('title') or title
        text = '\n'.join(texts)
        text = re.sub(r'<(system-reminder|command-[a-z-]+|local-command-[a-z]+|task-notification)[^>]*>.*?</\1>', '', text, flags=re.S).strip()
        if not text or text.startswith('[Request interrupted') or re.match(r"(You've hit your|API Error|Claude AI usage limit|Credit balance)", text):
            continue                                   # 中断/额度/接口报错，不是对话
        ts = d.get('timestamp') or ''
        try:
            t = datetime.fromisoformat(ts.replace('Z', '+00:00')).astimezone(tz()).strftime('%Y-%m-%d %H:%M')
        except ValueError:
            t = ''
        kan = d['type'] == 'user'
        msgs.append({'id': d.get('uuid'), 'time': t, 'who': S.me_name if kan else 'Claude', 'kan': kan, 'text': clean(text)[:3000]})
    return msgs, title


def check_claude_session(w):
    path = w.get('path') or ''
    if not os.path.exists(path):
        hit = [os.path.join(r, w['sid'] + '.jsonl') for r, _, fs in os.walk(os.path.join(S.claude_home, 'projects')) if w['sid'] + '.jsonl' in fs]
        path = hit[0] if hit else ''
    if not path:
        return None, '找不到这个会话的记录'
    msgs, _ = _session_tail(path)
    recent = msgs[-5:]
    last = recent[-1] if recent else None
    alive = any(s_['sid'] == w['sid'] for s_ in active_claude_sessions())
    ball = bool(last and not is_me(last))
    summary = (f"最新 {last['time'][5:]} {last['who']}" if last else '无对话') + ('（Claude 在等你回复）' if ball else '') + ('' if alive else '；会话已结束')
    return {'fp': last['id'] if last else '', 'summary': summary, 'ball_in_my_court': ball and alive,
            'recent': recent, 'kind': 'claude'}, None


CLAUDE_WINDOW_HOURS = 72
CLAUDE_WINDOW_MSGS = 40


def discover_claude(db, keys, quiet=False):
    """正在运行的会话里，最近 72 小时还没分拣过的对话 → 交给分拣按话题拆：
    Claude 请我拍板但我没回的、Claude 回报的结果，都收进来（归已有事项或建新事项）；已回应的决定、中间过程不收。"""
    groups = []
    cutoff = now() - timedelta(hours=CLAUDE_WINDOW_HOURS)
    for s_ in active_claude_sessions():
        msgs, title = _session_tail(s_['path'])
        busy = time.time() - os.path.getmtime(s_['path']) < 120
        win = []
        for m in msgs:
            try:
                t = datetime.strptime(m['time'], '%Y-%m-%d %H:%M').replace(tzinfo=tz())
            except ValueError:
                continue
            if t < cutoff:
                continue
            if busy and (now() - t).total_seconds() < 120:
                continue                               # 正在写的这一轮还没说完，下次再看
            win.append(dict(m, text=m['text'][:1200] if not is_me(m) else m['text'][:600]))
        win = win[-CLAUDE_WINDOW_MSGS:]
        if not win:
            continue
        routed = _already_routed([m['id'] for m in win])
        if all(m['id'] in routed for m in win):
            continue                                   # 这段对话都分拣过了
        label = (title or os.path.basename(s_['cwd'])).strip()[:40]
        groups.append({'kind': 'claude', 'chat': 'claude:' + s_['sid'], 'thread': '', 'guid': '', 'sid': s_['sid'],
                       'cwd': s_['cwd'], 'path': s_['path'], 'label': label,
                       'link': f"Claude 会话 {s_['cwd']}（claude --resume {s_['sid']}）",
                       'msgs': {m['id']: m for m in win}})
    return groups


def _merge_jira_groups(groups):
    """同一张 Jira 单既刚分配给我、又在 Lark/邮件里被提到时，并进那一组一起分拣，
    否则各组并行分拣互相看不见，会建出两个重复事项。"""
    jira = [g for g in groups if g.get('kind') == 'jira']
    rest = [g for g in groups if g.get('kind') != 'jira']
    for jg in jira:
        key = jg['guid']
        host = next((g for g in rest if any(key in (x.get('text') or '') for x in g['msgs'].values())), None)
        if host:
            host['msgs'].update(jg['msgs'])
            host.setdefault('jira_keys', []).append(key)
        else:
            rest.append(jg)
    return rest


LARK_MSG_WATCHES = ('lark_thread', 'lark_chat')


def wake_unanswered(db, skip_lark=False):
    """等对方的事项里，对方已回复而我还没处理的，拉回「轮到我」。返回被拉回的编号。
    skip_lark：认不出我在 Lark 上的身份时，Lark 消息不作为叫醒依据。"""
    ag = load_agent()
    back = []
    for it in db['items']:
        if it['status'] != 'waiting':
            continue
        view = it
        if skip_lark:
            view = dict(it, watch_state={k: v for k, v in (it.get('watch_state') or {}).items()
                                         if k.split(':', 1)[0] not in LARK_MSG_WATCHES})
        m = ag.unanswered_reply(view)
        if m:
            it['status'] = 'todo'
            it['unread'] = True
            it.setdefault('history', []).append(
                {'at': ts(), 'by': 'dbox', 'note': f"{m['time'][5:]} {m['who']} 回复了、你还没处理，等对方 → 轮到我"})
            back.append(it['id'])
    return back


def discover(db, quiet=False):
    """几个来源一起看：Lark @你 / 私聊、收件箱邮件、分配给你的 Lark 任务、正在运行且在等你回复的 Claude 会话（私密会话除外）。
    已被进行中事项跟踪的地方跳过（常规刷新会处理），其余交给 agent 分拣（归已有事项或建新事项）。"""
    keys = _tracked_keys(db)
    groups = []
    for src in (discover_lark, discover_mail, discover_tasks, discover_jira, discover_claude):
        try:
            groups += src(db, keys, quiet)
        except LarkMeMissing as e:
            _report_source_error('lark', str(e))
        except Exception as e:  # noqa: BLE001  一个来源挂掉不影响其他来源
            if not quiet:
                print(f"{src.__name__} 出错：{str(e)[:120]}")
    groups = _merge_jira_groups(groups)
    if not groups:
        return []
    notes = load_agent().triage_new(sys.modules[__name__], db, groups)
    for n in notes:
        if not quiet:
            print(n)
    return notes


def refresh(db, only=None, quiet=False):
    """只读刷新。同一个 watch 被多个事项共用时只查一次。
    挂整个会话（lark_chat）的事项：同一会话里的消息先由 agent 分拣给具体事项，每项只看分给自己的消息。"""
    cache = {}
    changed = []
    chat_jobs = {}
    SOURCE_ERRORS.clear()
    lark_blind = lark_me_missing()
    if lark_blind:        # 输出第一行就说清楚（定时任务的日志、Lark「刷新」的回复都看得见），退出码不变
        print(LARK_ME_WARNING, flush=True)
    if not only and not os.environ.get('DBOX_NO_DISCOVER'):
        before = {i['id'] for i in db['items']}
        discover(db, quiet)
        changed += [i['id'] for i in db['items'] if i['id'] not in before]
    # 同一个 Lark 话题挂在多个进行中事项上时，话题里的消息也像群聊一样逐条分拣给具体事项，
    # 不再一条新消息把几个事项都叫醒（12-09）
    thread_items = {}
    for it in db['items']:
        if it['status'] in ('done', 'archived'):
            continue
        for w in it.get('watch') or []:
            if isinstance(w, dict) and w.get('type') == 'lark_thread' and w.get('thread'):
                thread_items.setdefault(w['thread'], set()).add(it['id'])
    shared_threads = {t for t, ids in thread_items.items() if len(ids) > 1}
    for it in db['items']:
        if it['status'] in ('done', 'archived') or (only and it['id'] not in only):
            continue
        if it['status'] == 'snoozed' and it.get('snooze_until') and it['snooze_until'] <= ts():
            it['status'] = it.get('snooze_from', 'todo')
            it.setdefault('history', []).append({'at': ts(), 'by': 'dbox', 'note': '暂缓到期，恢复'})
            changed.append(it['id'])
        it.setdefault('watch_state', {})
        for w in it.get('watch') or []:
            if not isinstance(w, dict) or not w.get('type'):
                if not quiet:
                    print(f"{it['id']} 跳过无效跟踪记录：缺少 type")
                continue
            k = w['type'] + ':' + str(wkey(w))
            if lark_blind and w['type'] in LARK_MSG_WATCHES:
                st = it['watch_state'].setdefault(k, {'label': watch_label(w)})
                st['error'], st['checked'] = LARK_ME_MISSING, ts()
                _report_source_error('lark', LARK_ME_MISSING)
                continue
            if w['type'] == 'lark_chat':
                if k not in cache:
                    cache[k] = check_lark_chat(w)
                msgs, err = cache[k]
                if err:
                    st = it['watch_state'].setdefault(k, {'label': watch_label(w)})
                    st['error'], st['checked'] = err[:200], ts()
                    continue
                cj = chat_jobs.setdefault(w['chat'], {'msgs': {}, 'refs': [], 'label': w.get('label') or w['chat']})
                for m in msgs:
                    cj['msgs'][m['id']] = m
                cj['refs'].append((it, k, w))
                continue
            if w['type'] == 'lark_thread' and w.get('thread') in shared_threads:
                if k not in cache:
                    cache[k] = check_lark_thread(w)
                msgs, err = cache[k]
                if err:
                    st = it['watch_state'].setdefault(k, {'label': watch_label(w)})
                    st['error'], st['checked'] = err[:200], ts()
                    continue
                tj = chat_jobs.setdefault('thread:' + w['thread'], {'msgs': {}, 'refs': [], 'kind': 'thread', 'thread': w['thread'],
                                                                    'label': w.get('label') or w['thread']})
                for m in msgs:
                    tj['msgs'][m['id']] = m
                tj['refs'].append((it, k, w))
                continue
            if k not in cache:
                cache[k] = check(w)
            snap, err = cache[k]
            if err:
                prev = it['watch_state'].get(k)
                if prev is not None:
                    prev['error'] = err[:200]
                    prev['checked'] = ts()
                else:
                    it['watch_state'][k] = {'error': err[:200], 'checked': ts(), 'label': watch_label(w)}
                continue
            _apply_snap(it, k, w, snap, changed)
    if chat_jobs:
        routes, notes = load_agent().route_chats(sys.modules[__name__], db, chat_jobs)
        for chat, cj in chat_jobs.items():
            r = routes.get(chat, {})
            for it, k, w in cj['refs']:
                mine = sorted((m for m in cj['msgs'].values() if r.get(m['id']) == it['id']), key=lambda m: m['time'] or '')
                snap = lark_snapshot(mine, w)
                snap['routed'] = True
                prev = it['watch_state'].get(k) or {}
                _apply_snap(it, k, w, snap, changed, prev_routed_ok=bool(prev.get('routed')))
        for n in notes:
            if not quiet:
                print(n)
    woke = wake_unanswered(db, skip_lark=lark_blind)
    for iid in woke:
        if iid not in changed:
            changed.append(iid)
    db['last_refresh'] = ts()
    if not quiet:
        print(f"已刷新 {len(cache)} 个跟踪点，{len(changed)} 项有新动态：{' '.join(changed) or '无'}"
              + (f"；对方回了你还没处理、拉回轮到我：{' '.join(woke)}" if woke else ''))
    return changed


# ---------- 展示 ----------

def due_tag(it):
    d = it.get('due')
    if not d:
        return ''
    today = now().strftime('%Y-%m-%d')
    if d < today:
        return c(f' 已过期({d[5:]})', '31')
    if d == today:
        return c(' 今天到期', '31')
    return f' 截止{d[5:]}'


def hints(it):
    out = []
    for s in (it.get('watch_state') or {}).values():
        if s.get('ball_in_my_court'):
            if s.get('kind') == 'mail':
                out.append(c('对方已回信', '33'))
            elif s.get('kind') == 'claude':
                out.append(c('Claude 会话在等你回复', '33'))
            elif s.get('kind') != 'lark':
                out.append(c('需要你评审当前提交', '33'))
            else:
                out.append(c('对方最后发言' if it['status'] == 'waiting' else '对方在等你', '33'))
        if s.get('closed_hint'):
            out.append(c('外部已关闭，可考虑 done', '32'))
        if s.get('error'):
            out.append(c('刷新失败', '31'))
    return ' '.join(dict.fromkeys(out))


def line(it):
    bell = c('🔔', '33') if it.get('unread') else '  '
    pri = {'P0': c('P0', '31;1'), 'P1': c('P1', '33'), 'P2': 'P2'}[it['priority']]
    return f"{bell} {c(it['id'], '1')} {pri} {it['title']}{due_tag(it)}  {c(it.get('who', ''), '2')} {hints(it)}"


def sort_key(it):
    return (0 if it.get('unread') else 1, PRI_ORDER[it['priority']], it.get('due') or '9999', it['id'])


def cmd_ls(db, args):
    show_all = '--all' in args
    groups = ['todo', 'waiting'] + (['snoozed', 'done', 'archived'] if show_all else [])
    for g in groups:
        items = sorted([i for i in db['items'] if i['status'] == g], key=sort_key)
        if not items:
            continue
        print(c(f"\n■ {STATUS_LABEL[g]}（{len(items)}）", '36;1'))
        for it in items:
            print(line(it))
    rest = {g: sum(1 for i in db['items'] if i['status'] == g) for g in ('snoozed', 'done', 'archived')}
    if not show_all:
        print(c(f"\n暂缓 {rest['snoozed']} 项 / 已关闭 {rest['done']} 项 / 归档 {rest['archived']} 项（dbox ls --all 查看）", '2'))
    print(c(f"上次刷新 {db.get('last_refresh') or '从未'}；dbox show <ID> 看详情，dbox help 看命令", '2'))


def cmd_show(db, args):
    if not args:
        sys.exit('用法：dbox show <ID>')
    it = find(db, args[0])
    print(line(it))
    print(f"状态：{STATUS_LABEL[it['status']]}" + (f"（暂缓到 {it['snooze_until']}）" if it['status'] == 'snoozed' else ''))
    print(f"类型：{it.get('kind', '')}    相关人：{it.get('who', '')}    截止：{it.get('due') or '-'}")
    print(c('\n背景：', '1') + it.get('context', ''))
    print(c('下一步：', '1') + it.get('next', ''))
    for ln in it.get('links') or []:
        print('  · ' + ln)
    for s in (it.get('watch_state') or {}).values():
        print(c(f"\n[{s.get('label')}] 查于 {s.get('checked', '-')}", '36'))
        if s.get('error'):
            print('  刷新失败：' + s['error'])
            continue
        print('  ' + s.get('summary', ''))
        for m in s.get('recent') or []:
            print(f"    {m['time'][5:]} {m['who']}：{m['text'][:160]}")
    if it.get('history'):
        print(c('\n记录：', '1'))
        for h in it['history'][-8:]:
            print(f"  {h['at']} [{h.get('by', 'kan')}] {h['note']}")
    if it.get('unread'):
        it['unread'] = False
        return True


def set_status(db, args, status):
    if not args:
        sys.exit(f'用法：dbox {status} <ID> [备注]')
    it = find(db, args[0])
    note = ' '.join(args[1:])
    old = it['status']
    it['status'] = status
    it['unread'] = False
    it.setdefault('history', []).append({'at': ts(), 'by': 'kan', 'note': f"{STATUS_LABEL[old]} → {STATUS_LABEL[status]}" + (f"：{note}" if note else '')})
    print(f"{it['id']} → {STATUS_LABEL[status]}")
    return True


def parse_until(s, strict=True):
    s = (s or '').strip()
    m = re.fullmatch(r'(\d+)([hd])', s)
    if m:
        n, u = int(m.group(1)), m.group(2)
        return (now() + (timedelta(hours=n) if u == 'h' else timedelta(days=n))).strftime('%Y-%m-%d %H:%M')
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', s):
        return s + ' 09:00'
    if re.fullmatch(r'\d{2}-\d{2}', s):
        return f"{now().year}-{s} 09:00"
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}', s):
        return s.replace('T', ' ')
    if not strict:            # bot 给的时间格式不对就当它没给，别中断整轮
        return None
    sys.exit('时间格式：2h / 3d / 11-25 / 2026-11-25')


def cmd_snooze(db, args):
    if len(args) < 2:
        sys.exit('用法：dbox snooze <ID> <2h|3d|11-25> [备注]')
    it = find(db, args[0])
    until = parse_until(args[1])
    if it['status'] != 'snoozed':
        it['snooze_from'] = it['status']
    it['status'] = 'snoozed'
    it['snooze_until'] = until
    it.setdefault('history', []).append({'at': ts(), 'by': 'kan', 'note': f"暂缓到 {until}" + (f"：{' '.join(args[2:])}" if args[2:] else '')})
    print(f"{it['id']} 暂缓到 {until}")
    return True


def cmd_note(db, args):
    if len(args) < 2:
        sys.exit('用法：dbox note <ID> <内容>')
    it = find(db, args[0])
    it.setdefault('history', []).append({'at': ts(), 'by': 'kan', 'note': ' '.join(args[1:])})
    print('已记录')
    return True


def cmd_set(db, args):
    if len(args) < 3:
        sys.exit('用法：dbox set <ID> <priority|due|next|title|who> <值>')
    it = find(db, args[0])
    field, val = args[1], ' '.join(args[2:])
    if field not in ('priority', 'due', 'next', 'title', 'who'):
        sys.exit('只能改 priority / due / next / title / who')
    if field == 'priority' and val not in PRI_ORDER:
        sys.exit('priority 只能是 P0/P1/P2')
    it[field] = val
    it.setdefault('history', []).append({'at': ts(), 'by': 'kan', 'note': f"{field} = {val}"})
    print('已更新')
    return True


def cmd_add(db, args):
    if not args:
        sys.exit('用法：dbox add "标题" [--p P1] [--due 11-25] [--who 某人] [--next 下一步] [--wait] '
                 '[--thread omt_xxx] [--pr owner/repo#123] [--jira ABC-123]')
    title, opts, i = args[0], {}, 1
    while i < len(args):
        k = args[i]
        if k == '--wait':
            opts['wait'] = True
            i += 1
            continue
        opts[k.lstrip('-')] = args[i + 1]
        i += 2
    n = load_agent().next_item_num(db)
    watch = []
    if 'thread' in opts:
        watch.append({'type': 'lark_thread', 'thread': opts['thread']})
    if 'pr' in opts:
        repo, num = opts['pr'].split('#')
        org = ensure().github_org
        watch.append({'type': 'gh_pr', 'repo': repo if ('/' in repo or not org) else f'{org}/{repo}', 'number': int(num), 'review': True})
    if 'jira' in opts:
        watch.append({'type': 'jira', 'key': opts['jira']})
    due = opts.get('due')
    if due and re.fullmatch(r'\d{2}-\d{2}', due):
        due = f'{now().year}-{due}'
    it = {'id': f'D{n:02d}', 'title': title, 'kind': opts.get('kind', '跟进'), 'priority': opts.get('p', 'P1'),
          'status': 'waiting' if opts.get('wait') else 'todo', 'who': opts.get('who', ''), 'due': due,
          'next': opts.get('next', ''), 'context': opts.get('context', ''), 'links': [], 'watch': watch,
          'created': ts(), 'history': [{'at': ts(), 'by': 'kan', 'note': '新建'}]}
    db['items'].append(it)
    print(f"已新建 {it['id']}")
    return True


def cmd_open(db, args):
    it = find(db, args[0])
    urls = [re.search(r'https?://\S+', ln).group(0) for ln in it.get('links') or [] if re.search(r'https?://\S+', ln)]
    if not urls:
        sys.exit('这个事项没有链接')
    opener = 'open' if sys.platform == 'darwin' else 'xdg-open'
    for u in urls[:3]:
        subprocess.run([opener, u])


def cmd_seen(db, args):
    targets = db['items'] if not args or args[0] == 'all' else [find(db, a) for a in args]
    for it in targets:
        it['unread'] = False
    print(f'已标记 {len(targets)} 项为已读')
    return True


def cmd_brief(db, args):
    bk = load_agent().buckets(db['items'])
    todo = [i for i in db['items'] if bk[i['id']] == 'todo']
    p0 = sum(1 for i in todo if i['priority'] == 'P0')
    unread = [i['id'] for i in db['items'] if i.get('unread') and i['status'] != 'done']
    today = now().strftime('%Y-%m-%d')
    overdue = sum(1 for i in todo if i.get('due') and i['due'] <= today)
    waiting = sum(1 for i in db['items'] if bk[i['id']] == 'waiting')
    msg = f"决策箱：轮到你 {len(todo)} 项（P0 {p0}，今天或已到期 {overdue}），等对方 {waiting} 项"
    if unread:
        msg += f"，🔔 新动态 {len(unread)} 项（{' '.join(unread[:6])}）"
    print(c(msg + ' → 输入 dbox 打开', '36'))


HELP = """决策箱引擎命令（dbox <命令>；ID 可以只写数字：dbox show 3 = dbox show D03）
  dbox ls [--all]         纯文本列出「轮到我」和「等对方」（🔔 = 上次查看后有新动态）
  dbox show <ID>          看详情、最近消息、处理记录（看完自动清 🔔）
  dbox refresh [ID..] [--dry-run]   立即只读刷新（Lark、邮件、Lark 任务、GitHub PR、Jira、Claude 会话）并分拣新消息
  dbox done|archive|wait|todo <ID> [备注]   改状态
  dbox snooze <ID> 3d|2h|11-25 [备注]       暂缓，到期自动恢复
  dbox note <ID> <内容>    追加处理记录
  dbox set <ID> priority|due|next|title|who <值>
  dbox open <ID>          用浏览器打开事项里的链接
  dbox seen [ID..|all]    清 🔔
  dbox agent [N]          给最多 N 个现状有变化的「轮到我」事项预生成选项
  dbox auto [N] [--dry] [--full]   bot 自动处理「不用你判断」的那几轮；--full 再跑一轮托管 B
  dbox autocron           定时任务入口：续跑被打断的执行、刷新、预生成、托管、推送
  dbox push [ID..] [--dry-run]     立刻把有新选项的卡推到 Lark（不受推送时间窗限制）
  dbox lark listen|push|refresh|status   Lark 机器人
  dbox cost               agent 累计调用次数和花费"""


def load_agent():
    from . import agent
    return agent


AUTO_MAX = 8          # 一轮最多判断这么多项
AUTO_RUNS_MAX = 3     # 一轮最多派出这么多次只读核实（单次上限见 dbox_agent.BOT_RUN_BUDGET_USD）
READONLY_BANNER = ('只读核实任务（bot 自动派出，没有用户的对外授权）：只许读和查，'
                   '禁止发任何消息、禁止改 Jira/PR/配置/生产、禁止 push 或合并。查完把结论和证据写进报告。\n\n')


def autopilot(limit=AUTO_MAX, dry=False, quiet=False, runs_max=AUTO_RUNS_MAX):
    """bot：定期把「不需要我判断、做错也能一键撤回」的那几轮替他做掉。
    能做的只有四类：派只读核实、外部已证明完成就关闭、球在对方就转等对方、没动静就暂缓（外加改写过时的下一步）。
    要发消息、要拍板、要动生产的一律留给我。"""
    ag = load_agent()
    db = load()
    ag_pending = ag.pending_list()
    busy = {r['item_id'] for r in ag.runs_list() if r['status'] in ('queued', 'running')}
    today = now().strftime('%Y-%m-%d %H:%M（%a）')
    cands = []
    for it in db['items']:
        if it['status'] not in ('todo', 'waiting'):
            continue
        if it['id'] in busy or ag_pending.get(it['id']):
            continue                                   # 正在跑 / 有等我确认的建议，别插手
        b = ag.basis(it)
        if ag.auto_seen(it['id'], b):
            continue                                   # 这个现状已经判断过了
        cands.append((it, b))
    cands.sort(key=lambda x: (PRI_ORDER[x[0]['priority']], x[0].get('due') or '9999'))
    done_notes, runs_left = [], runs_max
    for it, b in cands[:limit]:
        tgt = reply_target(it)
        others, _ = ag.others_text(db['items'], it, reply_target, '')
        res, err = ag.autopilot_decide(it, bool(tgt), (tgt or {}).get('label', ''), today, others)
        if err or not res:
            if not quiet:
                print(f"{it['id']} 判断失败：{(err or '无结果')[:100]}")
            continue
        acts = [a for a in (res.get('actions') or []) if a.get('type') in ag.AUTO_ALLOWED]
        if res.get('decision') != 'act' or not acts:
            if not dry:
                ag.auto_mark(it['id'], b, 'hold', res.get('label', ''), res.get('why', ''), ts())
            if not quiet:
                print(f"{it['id']} 留给你：{res.get('label', '')[:60]}")
            continue
        applied, run_instr, capped = [], None, False
        for a in acts:
            t, text, to = a['type'], (a.get('text') or '').strip(), (a.get('to') or '').strip()
            if t == 'run':
                if runs_left <= 0:
                    capped = True        # 这轮派核实的额度用完了，下一轮再来，别记成「已判断过」
                    continue
                if not text:
                    continue
                run_instr = text
            elif t == 'status':
                if to == 'done' and not any(s.get('closed_hint') for s in (it.get('watch_state') or {}).values()):
                    applied.append(('note', f"bot 认为可以关闭（{res.get('why', '')[:60]}），但外部系统还没有确认，留给你按 d"))
                elif to == 'waiting' and ag.unanswered_reply(it):
                    applied.append(('note', "bot 想转「等对方」，但对方的新回复你还没处理，仍留在轮到我"))
                elif to == 'waiting' and not ag.waiting_on_other(
                        next((a2.get('text') for a2 in acts if a2.get('type') == 'next' and a2.get('text')), it.get('next'))):
                    applied.append(('note', f"bot 想转「等对方」，但下一步是 {S.me_name}/agent 要做的事，仍留在轮到我"))
                elif to in ('todo', 'waiting', 'done'):
                    applied.append(('status', to))
            elif t == 'snooze' and text:
                until = parse_until(text, strict=False)
                if it['status'] == 'waiting':
                    continue          # 「等对方」的事项本来就不在待办里，暂缓只会藏起它、还会吞掉对方的回复
                if not until:
                    applied.append(('note', f"bot 想暂缓到「{text[:40]}」，但这个时间格式没认出来，没有暂缓"))
                elif it['priority'] == 'P0':             # P0 不许被 bot 暂缓
                    applied.append(('note', f"bot 想暂缓到 {until}，但 P0 不自动暂缓，留给你定"))
                else:
                    if it.get('due') and until[:10] > it['due']:
                        until = it['due'] + ' 09:00'     # 也不许缓过截止日
                    applied.append(('snooze', until))
            elif t in ('note', 'next', 'due') and text:
                applied.append((t, text))
        if not applied and not run_instr:
            if not dry and not capped:
                ag.auto_mark(it['id'], b, 'hold', res.get('label', ''), '动作都不在允许范围内', ts())
            if not quiet:
                print(f"{it['id']} 跳过：" + ('这轮派核实的额度用完了，下一轮再看' if capped else '它想做的动作不在允许范围内'))
            continue
        detail = '；'.join(f"{t}={v}"[:80] for t, v in applied) + (f"；run={run_instr[:80]}" if run_instr else '')
        if dry:
            print(f"[演练] {it['id']} {res.get('label', '')} → {detail}")
            continue
        rid = None
        if run_instr:
            prompt = ag.build_run_prompt(it, READONLY_BANNER + run_instr, False, '', today, others)
            rid = ag.run_create(it['id'], READONLY_BANNER + run_instr, prompt, ts())
            runs_left -= 1
        with locked():
            db2 = load()
            x = find(db2, it['id'])
            x.setdefault('history', []).append(
                {'at': ts(), 'by': 'bot', 'note': f"自动处理：{res.get('label', '')}（{res.get('why', '')}）"})
            for t, v in applied:
                if t == 'status':
                    x['status'] = v
                    x['history'].append({'at': ts(), 'by': 'bot', 'note': f"状态 → {STATUS_LABEL[v]}"})
                elif t == 'snooze':
                    x['snooze_from'] = x['status']
                    x['status'], x['snooze_until'], x['snooze_by'] = 'snoozed', v, 'bot'
                    x['history'].append({'at': ts(), 'by': 'bot', 'note': f'暂缓到 {v}'})
                elif t == 'next':
                    x['next'], x['next_by'] = v, 'bot'
                    x['history'].append({'at': ts(), 'by': 'bot', 'note': f'下一步 → {v}'})
                elif t == 'due':
                    x['due'] = v
                    x['history'].append({'at': ts(), 'by': 'bot', 'note': f'截止 → {v}'})
                else:
                    x['history'].append({'at': ts(), 'by': 'bot', 'note': v})
            if rid:
                x['history'].append({'at': ts(), 'by': 'bot', 'note': f"派只读核实（run {rid}）：{run_instr[:200]}"})
            save(db2)
        ag.auto_mark(it['id'], b, 'act', res.get('label', ''), detail, ts())
        if rid:
            ag.launch_run(rid)
        done_notes.append(f"{it['id']} {res.get('label', '')}" + (f"（run {rid}）" if rid else ''))
        if not quiet:
            print(f"{it['id']} 已自动处理：{res.get('label', '')} → {detail}")
    return done_notes, len(cands[:limit])


# 托管分两档（用户 12-03）：b = 上面 autopilot 的整理类动作；B = 在此之上替我在已出好的选项里拍板并执行
FULL_MAX = 4          # B 一轮最多替我执行这么多项


def hosted_level():
    """'' = 没托管；'safe' = b；'full' = B。
    界面 b/B 或 Lark「托管」的开关优先：关 = 暂停文件，开 = hosted_level 文件；都没动过时看配置 [agent] hosted（默认 off）。"""
    if os.path.exists(ensure().bot_pause_file):
        return ''
    try:
        return 'full' if open(S.hosted_level_file).read().strip() == 'full' else 'safe'
    except OSError:
        return S.hosted if S.hosted in ('safe', 'full') else ''


HOSTED_DEFAULT_NOTICE = '托管默认已改为关闭；要保持原来的自动处理，在 [agent] hosted 写 safe'


def _hosted_default_notice(had_data):
    """旧数据目录（本轮开始前已有 items.json）、从没开关过托管、配置也没写 hosted：每轮提醒一次默认已改。"""
    if (not S.hosted and had_data and not os.path.exists(S.hosted_level_file)
            and not os.path.exists(S.bot_pause_file)):
        print(HOSTED_DEFAULT_NOTICE, file=sys.stderr, flush=True)


def _not_hosted_reason():
    if os.path.exists(S.bot_pause_file):
        return f"bot 自动处理已暂停（{S.bot_pause_file}）"
    return 'bot 自动处理没开（[agent] hosted = off；按 b / B 或把配置改成 "safe" / "full" 打开）'


def _last_msg_is_kan(it):
    msgs = [m for s in (it.get('watch_state') or {}).values() for m in (s.get('recent') or []) if m.get('time')]
    if not msgs:
        return False
    last = max(msgs, key=lambda m: m['time'])
    return bool(is_me(last) or last.get('who') == S.me_name)


def full_guard(it, o, external=lambda tgt: False):
    """选项落地前的硬规则（不靠模型自觉）。返回留给我的原因，或 None 表示可以执行。"""
    acts = o.get('actions') or []
    for a in acts:
        if a.get('type') in ('post', 'post_drop'):
            return 'agent 暂存的外发要你本人看过再发'
        if a.get('type') not in ('reply', 'status', 'snooze', 'note', 'next', 'priority', 'due', 'run'):
            return f"含不认识的动作 {a.get('type')}"
        if a.get('type') == 'reply' and S.send_review:
            return '对外发消息要你先看过（[send] review）'
        if a.get('type') == 'reply':
            if a.get('item') and a['item'] != it['id']:
                return f"要回复到别的事项（{a['item']}）的话题"
            if a.get('files'):
                return '回复带附件'
            if _last_msg_is_kan(it):
                return '最后一条是你发的，对方还没回，再发等于催人'
        if a.get('type') == 'priority' and a.get('to') == 'P0':
            return '要把优先级提到 P0'
        if a.get('type') == 'reply':
            # 自治策略（config policy / [items.<ID>] policy / [contacts] whitelist，dbox/policy.py）
            from .. import policy as policy_mod
            cfg = ensure().cfg
            verdict = policy_mod.decide(a, policy=str(cfg.get('policy') or 'balanced'), item_id=it['id'], config=cfg,
                                        contact_whitelisted=policy_mod.contact_whitelisted(a, raw_item=it, config=cfg))
            if verdict['decision'] != 'auto':
                return f"自治策略要你确认：{verdict['reason']}"
    if any(a.get('type') == 'reply' for a in acts):
        tgt = reply_target(it)
        if not tgt:
            return '找不到可回复的话题'
        if external(tgt):
            return '回复会发到外部群'
    return None


def autopilot_full(limit=FULL_MAX, dry=False, quiet=False):
    """托管 B：对「轮到我」、选项与现状一致的事项，让 Opus 判断我会不会毫不犹豫地选其中一个；
    会就原样执行那个选项（回复、派 agent、改状态都可以），不会就留给他。每个现状只判断一次。"""
    ag = load_agent()
    lk = load_lark()
    db = load()
    busy = {r['item_id'] for r in ag.runs_list() if r['status'] in ('queued', 'running')}
    pending = ag.pending_list()
    today = now().strftime('%Y-%m-%d %H:%M（%a）')
    cands = []
    for it in db['items']:
        if it['status'] != 'todo' or it['id'] in busy or pending.get(it['id']):
            continue
        b = ag.basis(it)
        gen = ag.cache_get(it['id'], b)
        if not gen or not gen.get('options') or ag.auto_seen(it['id'], 'B|' + b):
            continue
        cands.append((it, b, gen))
    cands.sort(key=lambda x: (PRI_ORDER[x[0]['priority']], x[0].get('due') or '9999'))
    done = []

    def external(tgt):
        return bool(chat_meta(tgt['mid']).get('external')) if tgt.get('mid') else False

    for it, b, gen in cands[:limit]:
        opts = gen['options']
        tgt = reply_target(it)
        others, _ = ag.others_text(db['items'], it, reply_target, '')
        res, err = ag.full_decide(it, opts, bool(tgt), (tgt or {}).get('label', ''), today, others)
        if err or not res:
            if not quiet:
                print(f"{it['id']} B 判断失败：{(err or '无结果')[:100]}")
            continue
        k = int(res.get('option') or 0)
        why = res.get('why', '')
        if res.get('decision') != 'act' or not (1 <= k <= len(opts)):
            if not dry:
                ag.auto_mark(it['id'], 'B|' + b, 'full-hold', '留给你', why, ts())
            if not quiet:
                print(f"{it['id']} B 留给你：{why[:60]}")
            continue
        o = opts[k - 1]
        hold = full_guard(it, o, external)
        if hold:
            if not dry:
                ag.auto_mark(it['id'], 'B|' + b, 'full-hold', o.get('label', ''), f'想选「{o.get("label", "")}」，但{hold}', ts())
            if not quiet:
                print(f"{it['id']} B 想选「{o.get('label', '')}」，但{hold}，留给你")
            continue
        if dry:
            print(f"[演练] {it['id']} B 会选 {k}：{o.get('label', '')}（{why}）")
            continue
        chosen = {'label': o.get('label', ''), 'actions': o['actions']}
        chosen.update({k: o[k] for k in ('precheck', 'auto_continue') if o.get(k)})
        ok, msg = lk.execute(sys.modules[__name__], ag, it['id'], chosen,
                             origin=f'全权托管替你选的：{why}', surface='全权托管 B')
        ag.auto_mark(it['id'], 'B|' + b, 'full-act' if ok else 'full-fail', o.get('label', ''),
                     (msg if ok else f'执行失败：{msg}')[:300], ts())
        if ok:
            done.append(f"{it['id']} {o.get('label', '')}")
        if not quiet:
            print(f"{it['id']} B {'已执行' if ok else '执行失败'}：{o.get('label', '')} → {str(msg)[:120]}")
    return done, len(cands[:limit])


def hosted_digest(since, until=None):
    """托管期间（since 起）做过的事，按「做了 / 替你拍板 / 核实 / 留给你」分组的文本行。"""
    ag = load_agent()
    with ag._auto_conn() as c:
        rows = c.execute("SELECT item_id, decision, label, detail, at FROM auto_log WHERE at >= ? AND at <= ? ORDER BY id",
                         (since, until or '9999')).fetchall()
    with ag._runs_conn() as c:
        runs = c.execute("SELECT id, item_id, status, substr(instruction,1,80) FROM runs WHERE started_at >= ? AND started_at <= ? "
                         "AND instruction LIKE ? ORDER BY id", (since, until or '9999', ag.BOT_PREFIX + '%')).fetchall()
    titles = {i['id']: i['title'][:30] for i in load()['items']}
    full = [r for r in rows if r[1] == 'full-act']
    fail = [r for r in rows if r[1] == 'full-fail']
    acts = [r for r in rows if r[1] == 'act']
    holds = [r for r in rows if r[1] in ('hold', 'full-hold')]
    lines = []
    lines += [f"  替你拍板  {r[0]} {titles.get(r[0], '')}：{r[2]}" for r in full]
    lines += [f"  执行失败  {r[0]} {titles.get(r[0], '')}：{r[2]}（{(r[3] or '')[:60]}）" for r in fail]
    lines += [f"  做了      {r[0]} {r[2]}" for r in acts]
    lines += [f"  核实      {r[1]} run {r[0]} {r[2]}" for r in runs]
    lines += [f"  留给你    {r[0]} {(r[3] or r[2] or '')[:60]}" for r in holds if r[1] == 'full-hold']
    head = f"替你拍板 {len(full)} 件、整理 {len(acts)} 件、派核实 {len(runs)} 次、留给你 {len(holds)} 件" + (f"、失败 {len(fail)} 件" if fail else '')
    return head, lines, len(full) + len(acts) + len(runs) + len(fail)


_CHAT_META = {}


def chat_meta(mid):
    """回复目标消息 → 所在会话 {chat, name, external}。查不到返回 {}。"""
    if mid in _CHAT_META:
        return _CHAT_META[mid]
    out, _ = run([S.lark_cli, 'im', '+messages-mget', '--message-ids', mid, '--as', 'user', '--no-reactions'], timeout=30)
    m = (((jload(out) or {}).get('data') or {}).get('messages') or [{}])[0]
    chat = m.get('chat_id')
    meta = {}
    if chat:
        out, _ = run([S.lark_cli, 'im', 'chats', 'get', '--params', json.dumps({'chat_id': chat}), '--as', 'user'], timeout=30)
        d = (jload(out) or {}).get('data') or {}
        meta = {'chat': chat, 'name': d.get('name') or '', 'external': bool(d.get('external')),
                'p2p': d.get('chat_mode') == 'p2p'}
    _CHAT_META[mid] = meta
    return meta


def web_send(chat_name, text, files=(), timeout=420, thread_probe=None, mentions=()):
    """走 [send] web_plugin 以我的身份发（外部群 / 带附件）。返回 (ok, 说明)。
    插件协议：stdin JSON {chat, text, files, thread_probe, mentions}，stdout 末行 JSON {"ok", "info"}。
    thread_probe：话题群里用来找到原话题的一段文字（要回的那条消息开头）。"""
    payload = {'chat': chat_name, 'text': text, 'files': list(files), 'thread_probe': thread_probe, 'mentions': list(mentions)}
    if os.environ.get('DBOX_DRYRUN_SEND'):
        return True, 'DRYRUN 网页版 ' + json.dumps({k: v for k, v in payload.items() if k != 'text'}, ensure_ascii=False)
    plugin = ensure().web_plugin
    if not plugin:
        return False, '这条要走网页版发送（外部群或带附件），但没有配置 [send] web_plugin'
    try:
        r = subprocess.run(shlex.split(plugin), input=json.dumps(payload, ensure_ascii=False),
                           capture_output=True, text=True, env=S.env(), timeout=timeout)
        d = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    except Exception as e:  # noqa: BLE001
        return False, f'网页版发送出错：{e}'
    if not d:
        return False, '网页版发送没有返回结果：' + (r.stderr or '')[-200:]
    return bool(d.get('ok')), d.get('info', '')


def chat_members(chat):
    """会话成员 {名字: open_id}（人和机器人都算）。取不到返回 {}，原因记在 _MEMBERS_ERR[chat]。"""
    out, err = run([S.lark_cli, 'im', '+chat-members-list', '--chat-id', chat, '--as', 'user', '--page-all'], timeout=60)
    d = (jload(out) or {}).get('data')
    if not isinstance(d, dict):
        _MEMBERS_ERR[chat] = (err or '返回内容解析不了')[:200]
        return {}
    _MEMBERS_ERR.pop(chat, None)
    return {u['name']: u['member_id'] for u in (d.get('users') or []) + (d.get('bots') or [])
            if u.get('name') and u.get('member_id')}


_MEMBERS_ERR = {}


# 正文里像「@Bob Lee」这样的点名：@ 前面不是字母数字/点（排除邮箱），后面跟大写字母开头的名字。
# 名字里的词只认字母（可带 ' -），带数字的「ABC-123」这类不算名字的一部分（「@QA ABC-123」）
_AT_LIKE = re.compile(r"(?<![\w.])@([A-Z][A-Za-z'\-]*(?![\w\-])(?: [A-Z][A-Za-z'\-]*(?![\w\-]))*)")


def find_mentions(text, members):
    """按会话成员名单找出正文里的「@全名」。返回 (按出现顺序的 [(名字, open_id)], 名单里找不到的 @xxx 列表)。
    长名优先（「@Bob Lee」不会被当成「@Bob」）。"""
    names = sorted(members, key=len, reverse=True)
    found, unknown = [], []
    if names:
        pat = re.compile(r'(?<![\w.])@(' + '|'.join(map(re.escape, names)) + r')(?![\w])')
        found = [(m.group(1), members[m.group(1)]) for m in pat.finditer(text)]
        rest = pat.sub('', text)
    else:
        rest = text
    unknown = [m.group(0) for m in _AT_LIKE.finditer(rest)]
    return found, unknown




def _inline_elems(line):
    """一行里的 **粗体** 拆成带 bold 样式的 text 元素，其余原样。"""
    out = []
    for k, seg in enumerate(re.split(r'\*\*(.+?)\*\*', line)):
        if seg:
            out.append({'tag': 'text', 'text': seg, 'style': ['bold'] if k % 2 else []})
    return out


def post_with_mentions(text, members):
    """带提及的正文 → post 消息体（JSON 串）。
    lark-cli --markdown 会把整段塞进一个 md 元素，提及虽然能生效，但会话列表的预览会原样露出 <at user_id=...>（12-04 实测）。
    所以有提及的行用原生 text + at 元素组成一段，其余连续的行仍合成一个 md 段（列表、粗体照常渲染）。"""
    names = sorted(members, key=len, reverse=True)
    pat = re.compile(r'(?<![\w.])@(' + '|'.join(map(re.escape, names)) + r')(?![\w])')
    paras, buf = [], []

    def flush():
        if any(x.strip() for x in buf):
            paras.append([{'tag': 'md', 'text': '\n'.join(buf).strip('\n')}])
        buf.clear()
    is_li = re.compile(r'^\s*(?:[-*+]|\d+[.)])\s')
    for line in text.split('\n'):
        if not pat.search(line):
            if buf and is_li.match(buf[-1]) and line.strip() and not is_li.match(line):
                flush()           # 列表后紧跟的普通行单独成段，不然会缩进成上一个列表项的续行
            buf.append(line)
            continue
        flush()
        els, pos = [], 0
        for m in pat.finditer(line):
            els += _inline_elems(line[pos:m.start()])
            els.append({'tag': 'at', 'user_id': members[m.group(1)]})
            pos = m.end()
        els += _inline_elems(line[pos:])
        paras.append(els)
    flush()
    return json.dumps({'zh_cn': {'content': paras}}, ensure_ascii=False)


def live_thread_anchor(mid):
    """mid 所在话题里最新一条没被撤回的消息 → (message_id 或 None, 话题消息总数)。"""
    out, _ = run([S.lark_cli, 'im', '+messages-mget', '--message-ids', mid, '--as', 'user', '--no-reactions'], timeout=30)
    m = (((jload(out) or {}).get('data') or {}).get('messages') or [{}])[0]
    thread = m.get('thread_id')
    if not thread:
        return None, 0
    out, _ = run([S.lark_cli, 'im', '+threads-messages-list', '--thread', thread, '--as', 'user', '--no-reactions',
                  '--order', 'desc', '--page-all'], timeout=60)
    ms = ((jload(out) or {}).get('data') or {}).get('messages') or []
    live = [x['message_id'] for x in ms if not x.get('deleted') and x.get('message_id') != mid]
    return (live[0] if live else None), len(ms)


def send_reply_any(tgt, text, files=()):
    """以我的身份回复，先过发消息防重复账本（engine/sendguard.py）：同一对象 24 小时内发过同样的话就不再发。"""
    from . import sendguard as sg
    gt = ('msg:' + tgt['mid']) if tgt.get('mid') else ('web:' + str(tgt.get('label') or ''))
    run_id = os.environ.get('DBOX_RUN_ID')
    ok, why, kind, row = sg.check_ex(gt, text, os.environ.get('DBOX_ITEM'), run_id)
    mine = run_id is None                 # 我在终端/Lark 卡片里选的，不是 agent 执行
    if not ok and kind == 'recent' and mine and sg.confirmed(gt, text):
        ok = True                         # 刚被拦过一次、看过之前那条后又选了同一条 = 我确认要发
    if not ok:
        prev = None if files else sg.sent_before(gt, text)   # 带附件的不算：账本只记正文，附件可能没发出
        if prev:   # 上次执行已经发出、后面步骤没走完：这条回复算已完成，不重发
            when = stamp(prev['at'], '%m-%d %H:%M')
            return True, f'{when} 已发过同样的内容，没有重发', 'already'
        if kind == 'recent' and mine:
            # 界面里没法「在命令前加 DBOX_SEND_AGAIN」：改成看过之前那条后再选一次就发
            sg.mark_blocked(gt, text, os.environ.get('DBOX_ITEM'))
            why = (f"{stamp(row['at'], '%H:%M')} {sg._who(row)} 刚在这里发过：「{(row['text'] or '')[:150]}」。"
                   f"看一下是不是重复；确认要发，{sg.CONFIRM_S // 60} 分钟内再选一次这个选项就会发出")
        return False, why, 'guard'
    res = _send_reply_any(tgt, text, files)
    if res[0] and not os.environ.get('DBOX_DRYRUN_SEND'):
        sg.settle(sg.reserve(gt, text, os.environ.get('DBOX_ITEM'), run_id, res[2]), True)
    return res


def _send_reply_any(tgt, text, files=()):
    """统一的「以我身份回复」：内部会话无附件走开放接口；外部群或带附件走网页版。返回 (ok, 说明, 通道)。
    正文里的「@全名」会变成真正的提及（12-04 之前接口发出去是纯文本「@名字」，对方收不到通知）；
    @ 了会话里没有的人就不发，免得又发成纯文本。"""
    meta = chat_meta(tgt['mid']) if tgt.get('mid') else {}
    members = chat_members(meta['chat']) if meta.get('chat') else {}
    mentions, unknown = find_mentions(text or '', members)
    if unknown and meta.get('chat') and meta['chat'] in _MEMBERS_ERR:
        return False, (f"取不到这个会话的成员（{_MEMBERS_ERR[meta['chat']]}），正文里的 "
                       + '、'.join(unknown) + ' 没法变成提及，没有发送'), 'api'
    if unknown:
        return False, ('正文里 ' + '、'.join(unknown) + ' 不是这个会话里的人（或名字没写全），提及不到，没有发送；'
                       '团队/角色（如客服、QA）不能 @，去掉 @ 或改成具体的人名'), 'api'
    via_web = bool(files) or meta.get('external')
    if not via_web:
        body = ['--content', post_with_mentions(text, members), '--msg-type', 'post'] if mentions else ['--markdown', text]
        args = [S.lark_cli, 'im', '+messages-reply', '--message-id', tgt['mid'], *body, '--as', 'user']
        if tgt.get('thread'):
            args.insert(5, '--reply-in-thread')
        if os.environ.get('DBOX_DRYRUN_SEND'):
            return True, 'DRYRUN ' + json.dumps(args, ensure_ascii=False), 'api'
        out, err = run(args, timeout=60)
        d = jload(out) or {}
        e = str(err or d.get('error') or '')
        if not d.get('ok') and '230011' in e:
            # 要回的那条被撤回了：话题还在就改回同一话题里最新一条还在的消息，仍只发在话题里；
            # 话题整个被撤回/删除就不发——不改发到群聊主界面，也不擅自换成 Jira
            alt, n = live_thread_anchor(tgt['mid']) if tgt.get('thread') else (None, 0)
            if not alt:
                why = ('原话题已被整个撤回/删除（%d 条都没了），没有发送；需要的话改成在对应 Jira 单里评论' % n
                       if tgt.get('thread') else '要回复的那条消息已被撤回，没有发送')
                return False, why, 'api'
            args[args.index(tgt['mid'])] = alt
            out, err = run(args, timeout=60)
            d = jload(out) or {}
            e = str(err or d.get('error') or '')
        if d.get('ok'):
            return True, (d.get('data') or {}).get('message_id'), 'api'
        if not any(k in e for k in ('230027', 'user_unauthorized', 'external-chat', 'tenant policy', 'admin policy')):
            return False, e[-300:], 'api'
        if not ensure().web_plugin:          # 没有网页发送插件：如实报接口的错，不回退
            return False, e[-300:], 'api'
        via_web = True                      # 接口被外部群策略拦住 → 改走网页版
    name = meta.get('name')
    if not name and meta.get('p2p'):
        # 私聊没有会话名，网页版里会话标题就是对方的名字
        others = [n for n, oid in members.items() if oid != S.me_cli_id]
        name = others[0] if len(others) == 1 else ''
    if not name:
        return False, '找不到这个会话的名字，网页版无法定位会话', 'web'
    probes = None
    if tgt.get('thread'):
        # 原消息在话题里，就只能回到那个话题；定位不到宁可不发，也不落到群聊主界面（用户 12-04）
        probes = web_thread_probes(tgt['mid']) if tgt.get('mid') else []
        if not probes:
            return False, '原消息在话题里，但取不到话题内容，网页版定位不到话题，没有发送（不会改发到群聊主界面）', 'web'
    ok, info = web_send(name, text, files, thread_probe=probes, mentions=[n for n, _ in mentions])
    return ok, info, 'web'


def _web_visible_text(mid):
    """一条消息在网页上能看到的一段文字（去掉 @ 提及、链接、列表符号），取最长的一行前 40 字；取不到返回 None。"""
    out, _ = run([S.lark_cli, 'im', '+messages-mget', '--message-ids', mid, '--as', 'user', '--no-reactions'], timeout=60)
    msgs = ((jload(out) or {}).get('data') or {}).get('messages') or []
    if not msgs:
        return None
    c = str(msgs[0].get('content') or '')
    m = re.match(r'\s*<card title="([^"]+)"', c)
    if m:
        c = m.group(1)
    c = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', c)          # [文字](链接) → 文字
    c = re.sub(r'<at\b[^>]*>.*?</at>', '\n', c)                 # 提及在网页上显示成「@名字」：在这里断开，只取提及之间的一段
    for mt in msgs[0].get('mentions') or []:
        if mt.get('name'):
            c = c.replace('@' + mt['name'], '\n')
    c = re.sub(r'<[^>]+>', ' ', c)
    c = re.sub(r'[*`]', '', c)                                   # 粗体/代码符号网页上不显示；下划线是正文（kong_oap.py）
    lines = [re.sub(r'^\s*(?:[-+•>#]+|\d+[.)、])\s*', '', ln) for ln in c.split('\n')]   # 列表/引用/标题符号
    lines = [re.sub(r'\s+', ' ', ln).strip() for ln in lines]
    lines = [ln for ln in lines if len(ln) >= 6]
    if not lines:
        return None
    return max(lines, key=len)[:40].strip() or None


def web_thread_probes(mid):
    """网页版在群里找原话题用的文字：先话题首条（普通群主聊天、话题群卡片顶部都看得到），再要回的这条。"""
    out, _ = run([S.lark_cli, 'api', 'GET', f'/open-apis/im/v1/messages/{mid}', '--as', 'user'], timeout=60)
    items = ((jload(out) or {}).get('data') or {}).get('items') or [{}]
    root = items[0].get('root_id')
    probes = []
    for x in ([root] if root and root != mid else []) + [mid]:
        t = _web_visible_text(x)
        if t and t not in probes:
            probes.append(t)
    return probes


def load_lark():
    from . import larkd
    return larkd


AUTO_CONTINUE_MAX = 6      # 改→自测→合→发 一整轮，3 段常不够
CONTINUE_TAG = '（自动接续'


def _auto_continue(ag, r, report, it, db):
    """报告里有 continue_with（剩下的步骤不需要我拍板）就自动新开一次执行接着做，最多接续 3 次。
    bot 派的只读核实不接续。返回新 run id 或 None。调用方持锁。"""
    cont = ((report or {}).get('continue_with') or '').strip()
    if not cont or (r['instruction'] or '').startswith(ag.BOT_PREFIX):
        return None
    depth, cur = 0, r
    while cur and ag.is_auto_segment(cur['instruction']) and cur.get('parent_run'):   # 自动续跑的那段也算一段
        depth += 1
        cur = ag.run_get(cur['parent_run'])
    if depth >= AUTO_CONTINUE_MAX:
        it.setdefault('history', []).append({'at': ts(), 'by': 'agent', 'note': f"已自动接续 {depth} 次仍未做完，停下等你看报告：{cont[:200]}"})
        return None
    root = cur or r
    done = []
    walk = r
    while walk:
        try:
            done = (json.loads(walk['report_json'] or '{}').get('done') or []) + done
        except ValueError:
            pass
        walk = ag.run_get(walk['parent_run']) if walk.get('parent_run') and ag.is_auto_segment(walk['instruction']) else None
    instr = (f"{CONTINUE_TAG}第 {depth + 1} 次，原始指令见下）{cont}\n\n原始指令：{root['instruction']}\n\n"
             "前面几段已完成（先核实结果，不要重复做已完成的对外动作）：\n" + '\n'.join('- ' + d for d in done[-20:])
             + f"\n\n最终报告要覆盖整件事（含前面几段做的），需要{S.me_name}确认的事统一放进 proposed。")
    others, _ = ag.others_text(db['items'], it, reply_target, instr)
    tgt = reply_target(it)
    prompt = ag.build_run_prompt(it, instr, bool(tgt), (tgt or {}).get('label', ''), now().strftime('%Y-%m-%d %H:%M（%a）'), others)
    nid = ag.run_create(it['id'], instr, prompt, ts(), parent=r['id'])
    ag.run_update(r['id'], seen=1, consumed=1)       # 中间段报告不单独提醒，内容都进了接续那段
    it.setdefault('history', []).append({'at': ts(), 'by': 'agent', 'note': f"没做完、剩下的不需要你拍板，自动接着做（run {nid}）：{cont[:200]}"})
    return nid


def resume_interrupted(only=None, quiet=True):
    """被打断（超时/进程被杀/机器休眠）的执行自动续跑一次；续跑那段再断才交给我。
    Lark 监听每 5 分钟、autocron 每小时、runner 自己停下时都会调；靠 resume_eligible 去重，谁先到谁做。"""
    ag = load_agent()
    started = []
    with locked():
        cands = [r for r in ag.resume_candidates() if only is None or r['id'] == only]
        if not cands:
            return []
        db = load()
        busy = {r['item_id'] for r in ag.runs_list() if r['status'] in ('queued', 'running')}
        for r in cands:
            it = next((i for i in db['items'] if i['id'] == r['item_id']), None)
            if not it or it['status'] in ('done', 'archived') or it['id'] in busy or not ag.resume_eligible(r):
                continue
            left = ag.kill_leftovers(r)          # 旧 agent 若还活着先停掉，再接着做
            instr = ag.resume_instruction(r, auto=True)
            others, _ = ag.others_text(db['items'], it, reply_target, instr)
            tgt = reply_target(it)
            prompt = ag.build_run_prompt(it, instr, bool(tgt), (tgt or {}).get('label', ''),
                                         now().strftime('%Y-%m-%d %H:%M（%a）'), others)
            nid = ag.run_create(it['id'], instr, prompt, ts(), parent=r['id'])
            ag.run_update(r['id'], seen=1, consumed=1)      # 被打断那段不单独提醒，结果看续跑那段
            it.setdefault('history', []).append({'at': ts(), 'by': 'dbox', 'note': f"run {r['id']} 被打断（{(r.get('error') or '')[:60]}），自动续跑一次（run {nid}）"
                                                     + (f"；先停掉了上次残留的 agent 进程 {len(left)} 个" if left else '')})
            busy.add(it['id'])
            started.append(nid)
        save(db)
    for nid in started:
        ag.launch_run(nid)
    if started and not quiet:
        print(f"{ts()} 自动续跑被打断的执行：{' '.join(f'run {n}' for n in started)}")
    return started


def reply_target(it):
    """这一项能不能在 Lark 回复、回到哪条消息：优先对方在等我回的、对方最后发言最新的那个跟踪点。
    话题：回话题里最新一条；会话：回对方最后一条（引用它）。没有就返回 None。"""
    def rank(kv):
        rec = kv[1].get('recent') or []
        last_other = max((msg_time(m.get('time')) for m in rec if not is_me(m)), default='')
        return (bool(kv[1].get('ball_in_my_court')), last_other)
    for key, s in sorted((it.get('watch_state') or {}).items(), key=rank, reverse=True):
        rec = s.get('recent') or []
        if s.get('kind') != 'lark' or not rec:
            continue
        if key.startswith('lark_thread:'):
            return {'mid': rec[-1]['id'], 'thread': True, 'label': s.get('label', '')}
        other = [m for m in rec if not is_me(m)]
        if other:
            return {'mid': other[-1]['id'], 'thread': False, 'label': s.get('label', ''),
                    'quote': f"{other[-1]['who']}：{other[-1]['text'][:40]}"}
    return None


def reply_target_for(it, text):
    """按回复正文定发到哪：正文 @ 了谁，就发到挂着的 Lark 会话/话题里这个人最近说过话的那个；
    没 @ 人或哪处都没他，退回 reply_target 的默认选法。
    （默认选法可能落在只有机器人通知、被 @ 的人根本不在的群，@ 不到人就会被拒发。）"""
    tags = [m.group(1) for m in _AT_LIKE.finditer(text or '')]
    if tags:
        best = None
        for key, s in (it.get('watch_state') or {}).items():
            rec = s.get('recent') or []
            if s.get('kind') != 'lark' or not rec:
                continue
            said = [m for m in rec if not is_me(m) and m.get('who')
                    and any(t == m['who'] or t.startswith(m['who'] + ' ') for t in tags)]
            if not said:
                continue
            last = said[-1]
            if key.startswith('lark_thread:'):
                cand = {'mid': rec[-1]['id'], 'thread': True, 'label': s.get('label', '')}
            else:
                cand = {'mid': last['id'], 'thread': False, 'label': s.get('label', ''),
                        'quote': f"{last['who']}：{last['text'][:40]}"}
            if best is None or msg_time(last.get('time')) > best[0]:
                best = (msg_time(last.get('time')), cand)
        if best:
            return best[1]
    return reply_target(it)


def _regen_options(ag, iid):
    """按事项的最新状态（含刚回来的报告）重新出一组选项，写进 generations。"""
    db = load()
    it = find(db, iid)
    if it['status'] in ('done', 'archived'):
        return
    tgt = reply_target(it)
    others, rids = ag.others_text(db['items'], it, reply_target, '')
    b = ag.basis(it)
    res, err = ag.suggest(it, bool(tgt), (tgt or {}).get('label', ''), now().strftime('%Y-%m-%d %H:%M（%a）'),
                          parse_until, others=others, reply_items=rids)
    if not res:
        print(f'{ts()} {iid} 报告后重出选项失败：{err}')
        return
    ag.cache_put(iid, b, res, 'suggest', None, now_ts=ts())
    ag.apply_digest(sys.modules[__name__], iid, res, b)
    print(f"{ts()} {iid} 报告后已重出 {len(res.get('options') or [])} 个选项")


def main(argv=None):
    """引擎命令分发（dbox <命令>；界面由 dbox/cli.py 负责，这里只处理引擎命令）。"""
    argv = list(sys.argv[1:] if argv is None else argv)
    ensure()
    cmd = argv[0] if argv else 'ls'
    args = argv[1:]
    if cmd in ('help', '-h', '--help'):
        print(HELP)
        return
    readonly = {'ls': cmd_ls, 'brief': cmd_brief, 'open': cmd_open}
    writers = {'show': cmd_show, 'done': lambda d, a: set_status(d, a, 'done'),
               'archive': lambda d, a: set_status(d, a, 'archived'),
               'wait': lambda d, a: set_status(d, a, 'waiting'), 'todo': lambda d, a: set_status(d, a, 'todo'),
               'snooze': cmd_snooze, 'note': cmd_note, 'set': cmd_set, 'add': cmd_add, 'seen': cmd_seen}
    if cmd in readonly:
        readonly[cmd](load(), args)
        return
    if cmd == 'refresh' or cmd == 'cron':
        if '--dry-run' in args:            # 演练：照常查询和分拣，但不起 agent、不发消息、不落盘
            args = [a for a in args if a != '--dry-run']
            S.no_agent = S.no_save = True
            os.environ['DBOX_DRYRUN_SEND'] = '1'
        if cmd == 'cron':
            h = now().hour
            if h < 8 or h >= 23:
                return
        # 先在锁外做网络查询会和用户命令互相覆盖，这里整体持锁；单次刷新约 1 分钟
        with locked():
            db = load()
            changed = refresh(db, only=[find(db, a)['id'] for a in args] or None, quiet=(cmd == 'cron'))
            save(db)
        if S.no_save:
            print(f"{ts()} 演练刷新：{len(changed)} 项有新动态：{' '.join(changed) or '无'}（未保存）")
            return
        if cmd == 'cron':
            ag0 = load_agent()
            stale = ag0.archive_stale_reports((now() - timedelta(hours=48)).strftime('%Y-%m-%d %H:%M'),
                                             closed_ids=[i['id'] for i in db['items'] if i['status'] in ('done', 'archived')])
            ok, n, errs = ag0.pregenerate(sys.modules[__name__])
            print(f'{ts()} cron 刷新完成；agent 预生成 {ok}/{n}' + (f"；失败 {'; '.join(errs)[:300]}" if errs else ''))
        return
    if cmd in ('exec-run', 'run'):       # 后台执行一次 agent run（launch_run 派出）
        ag = load_agent()
        rid = int(args[0]) if args and args[0].isdigit() else 0
        if not ag.run_get(rid):
            sys.exit(f'没有 run {args[0] if args else ""}')
        report, err = ag.execute_run(rid, ts)
        if err == ag.STOPPED_TEXT:       # 排队时就被「停止」了：停止那边已经记过历史
            return
        r = ag.run_get(rid)
        resumable = (not report) and ag.resume_eligible(r)     # 只是被打断：自动续跑，不打扰 用户
        with locked():
            db = load()
            it = find(db, r['item_id'])
            rs = None if report else ag.limit_hit(err)
            note = f"agent 执行（run {rid}）" + (f"：{report.get('summary', '')[:300]}" if report else
                                                 (f" 中断：Claude 额度用完（{rs} 重置），在执行报告里按 r 接着做" if rs else f" 失败：{err}"))
            if not report:
                tr = ag.run_trail(r['log_path'], 4)
                if tr:
                    note += '；中断前最后几步：' + ' / '.join(tr)[:300]
                try:
                    failure = json.loads(r.get('report_json') or '{}')
                except (TypeError, ValueError):
                    failure = {}
                if failure.get('error_code'):
                    note += f"；结构化失败[{failure['error_code']}]：{failure.get('summary', '')[:220]}"
            it.setdefault('history', []).append({'at': ts(), 'by': 'agent', 'note': note})
            if report:
                for d_ in (report.get('done') or [])[:8]:
                    it['history'].append({'at': ts(), 'by': 'agent', 'note': '已执行：' + d_[:200]})
                for f_ in (report.get('findings') or [])[:6]:
                    it['history'].append({'at': ts(), 'by': 'agent', 'note': '发现：' + f_[:240]})
                props = report.get('proposed') or []
                if props:
                    it['history'].append({'at': ts(), 'by': 'agent', 'note': f"待你确认 {len(props)} 件：" + '；'.join(p_['label'] for p_ in props)[:300]})
            nxt = _auto_continue(ag, r, report, it, db)
            it['unread'] = not (nxt or resumable)          # 自动接续/续跑时中间报告不打扰，最后一段做完才提醒
            # 派 agent 时选项常把事项改成「等对方」——那是在等 agent，不是等别人。
            # agent 做完（且没在执行中自己判断要等某人）就回到「轮到我」看报告、定下一步（用户 12-02）。
            if not nxt and not resumable and it['status'] == 'waiting':
                started = (r.get('started_at') or '')[:16]
                waited_by_run = any('→ 等对方' in (h.get('note') or '') and (h.get('at') or '') > started
                                    for h in it.get('history') or [])
                if not waited_by_run:
                    it['status'] = 'todo'
                    it['history'].append({'at': ts(), 'by': 'dbox',
                                          'note': f"agent 执行{'完' if report else '中断'}（run {rid}），等对方 → 轮到我：看报告、定下一步"})
            save(db)
        print(f'{ts()} run {rid} {"完成" if report else "失败"}' + (f'，自动接续 run {nxt}' if nxt else ''))
        if resumable:
            resume_interrupted(only=rid, quiet=False)
            return
        if nxt:
            ag.launch_run(nxt)
            return
        # 出了报告就按最新情况重新出选项：我打开时选项已经是新的，不用再按回车等（12-02）
        try:
            _regen_options(ag, r['item_id'])
        except Exception as e:  # noqa: BLE001 - 出选项失败不影响报告；界面回车时还会兜底重出
            print(f'{ts()} run {rid} 报告后重出选项失败：{str(e)[:200]}')
        return
    if cmd in ('auto', 'autocron'):
        had_data = os.path.exists(S.data)
        if cmd == 'autocron':
            h = now().hour
            # 托管开着时夜里也跑：我下班后由 agent 接手（12-02）；没托管时夜里不跑
            if (h < 8 or h >= 23) and not hosted_level():
                return
            try:     # 兜底：Lark 监听没在跑时，被打断的执行也能在一小时内自动续上
                resume_interrupted(quiet=False)
            except Exception as e:  # noqa: BLE001
                print(f"{ts()} 自动续跑检查失败：{e}")
            # 10 分钟一次的定时刷新已停掉（用户 11-25），改由 bot 每轮开头自己刷一次
            with locked():
                db = load()
                changed = refresh(db, quiet=True)
                save(db)
            stale = load_agent().archive_stale_reports(
                (now() - timedelta(hours=48)).strftime('%Y-%m-%d %H:%M'),
                closed_ids=[i['id'] for i in db['items'] if i['status'] in ('done', 'archived')])
            ok, n, errs = load_agent().pregenerate(sys.modules[__name__])
            print(f"{ts()} 刷新完成，{len(changed)} 项有新动态：{' '.join(changed) or '无'}；预生成选项 {ok}/{n}"
                  + (f"；归档 {stale} 份超过 48 小时没看的旧报告" if stale else '')
                  + (f"；失败 {'; '.join(errs)[:200]}" if errs else ''))
        dry = '--dry' in args
        nums = [a for a in args if a.isdigit()]
        rmax = int(args[args.index('--runs') + 1]) if '--runs' in args[:-1] else AUTO_RUNS_MAX
        if cmd == 'autocron' and not hosted_level():
            # 没托管（默认、或按 b 暂停）：刷新、收录、出选项、推送照常，bot 不自己动手
            _hosted_default_notice(had_data)
            print(f"{ts()} {_not_hosted_reason()}")
            notes, n = [], 0
        else:
            notes, n = autopilot(limit=int(nums[0]) if nums else AUTO_MAX, dry=dry, quiet=(cmd == 'autocron'), runs_max=rmax)
        if (cmd == 'autocron' or not notes) and n:
            print(f"{ts()} bot 看了 {n} 项，自动处理 {len(notes)} 项" + (f"：{'；'.join(notes)[:400]}" if notes else ''))
        if hosted_level() == 'full' or (cmd == 'auto' and '--full' in args):
            fdone, fn = autopilot_full(dry=dry, quiet=(cmd == 'autocron'))
            if fn:
                print(f"{ts()} 托管 B 看了 {fn} 项，替你拍板 {len(fdone)} 项" + (f"：{'；'.join(fdone)[:400]}" if fdone else ''))
            if cmd == 'autocron' and not dry:
                try:     # B 档每轮把过去一小时做了什么主动推到 Lark；什么都没做就不推
                    since = (now() - timedelta(minutes=61)).strftime('%Y-%m-%d %H:%M')
                    head, lines, cnt = hosted_digest(since)
                    if cnt:
                        load_lark().send_text(f"全权托管 · 过去一小时：{head}\n" + '\n'.join(lines[:30])
                                              + '\n\n回「托管」随时查；回「托管 3h」看更长时间。')
                except Exception as e:  # noqa: BLE001
                    print(f"{ts()} 托管 B 小结推送失败：{e}")
        if cmd == 'autocron':
            try:     # 把「轮到我」且有新选项的事项推到 Lark 私聊；推送失败不影响本轮其他结果
                sent = load_lark().push(sys.modules[__name__], quiet=True)
                print(f"{ts()} Lark 推送 {len(sent)} 张" + (f"：{' '.join(sent)}" if sent else ''))
            except Exception as e:  # noqa: BLE001
                print(f"{ts()} Lark 推送失败：{e}")
        return
    if cmd == 'lark':
        load_lark().main(args, core=sys.modules[__name__])
        return
    if cmd in ('push', '推送'):          # 立刻把有新选项的卡推到 Lark，不受推送时间窗限制
        load_lark().main(['push', '--now'] + args, core=sys.modules[__name__])
        return
    if cmd == 'agent':
        ag = load_agent()
        limit = int(args[0]) if args and args[0].isdigit() else 40
        ok, n, errs = ag.pregenerate(sys.modules[__name__], limit=limit)
        print(f'预生成 {ok}/{n}' + (f"；失败：{'; '.join(errs)}" if errs else ''))
        return
    if cmd == 'cost':
        for kind, cnt, usd in load_agent().cost_stats():
            print(f"{'出选项' if kind == 'suggest' else '解读你的决策'}：{cnt} 次，约 ${usd}")
        return
    if cmd in writers:
        with locked():
            db = load()
            if writers[cmd](db, args):
                save(db)
        return
    sys.exit(f'未知命令 {cmd}\n\n{HELP}')


if __name__ == '__main__':
    main()
