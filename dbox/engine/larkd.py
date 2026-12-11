"""决策箱 × Lark：机器人把「轮到我」的事项推成卡片，我在私聊里回一句话就能下决策。

  dbox lark push [--dry-run]   推送有新选项的事项（autocron 每轮末尾也会调一次；受时间窗限制）
  dbox push [ID..] [--dry-run] 立刻推送（= dbox lark push --now，不受时间窗限制）
  dbox lark refresh   先拉新消息、给缺选项的事项出选项，再立刻推送
  dbox lark listen    常驻：收我发给机器人的私聊
  dbox lark status    看推过哪些卡、有没有待选的动作

在事项卡片下面「回复到话题」：
  1 / 2 / 3         直接执行卡片上的第几个选项
  0                 直接关闭此项（不发消息，可在终端恢复）
  先跑数…            自己下决策，agent 落成动作后直接执行（有两种理解时先回 1 / 2 选一个）
  停止              立刻停掉这一项正在跑的 agent，回报已做的步骤和影响范围（主聊天里 = 停掉全部）
主聊天里：D12（推那一项的卡片）、列表、帮助；也兼容「D12 1」「D12 停止」这种写法，回复会落到那张卡的话题里。
只处理我本人（[me] lark_open_id）在私聊里发的消息。
机器人应用：[lark] app_id / app_secret_cmd / api_base；推送时间窗：[lark] quiet_from / quiet_to / holiday_calendar / holiday_tag。
"""
import json
import os
import queue
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

PUSH_MAX = 5                                          # 一轮最多推几张，避免刷屏
PENDING_TTL_MIN = 60                                  # 两种理解 / 外部群草稿多久内回「1」「已发」有效
MSG_MAX_AGE_S = 900                                   # 断线重连后补投的旧消息不处理
from . import conf
from .conf import S, ensure


class NotConfigured(RuntimeError):
    """缺少推送 / 监听需要的配置项。"""


def load_core():
    from . import core
    return core


def load_agent_mod():
    from . import agent
    return agent


def _me_open_id():
    oid = ensure().me_lark_open_id
    if not oid:
        raise NotConfigured('请配置 [me] lark_open_id（机器人应用下你的 open_id；dbox lark whoami 可以查）')
    return oid


# ---------------- Lark 接口 ----------------
_tok = {'v': None, 'exp': 0}


def _secret():
    st = ensure()
    if not (st.app_id and st.app_secret_cmd):
        raise NotConfigured('请配置 [lark] app_id 和 app_secret_cmd（机器人应用的凭证）')
    sec = st.secret(st.app_secret_cmd)
    if not sec:
        raise NotConfigured(f'[lark] app_secret_cmd 没有输出（{st.app_secret_cmd}）')
    return sec


def _call(method, path, body=None, auth=True):
    h = {'Content-Type': 'application/json; charset=utf-8'}
    if auth:
        h['Authorization'] = 'Bearer ' + token()
    req = urllib.request.Request(ensure().api_base + path, json.dumps(body).encode() if body is not None else None, h, method=method)
    try:
        return json.load(urllib.request.urlopen(req, timeout=20))
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)
        except ValueError:
            return {'code': e.code, 'msg': str(e)}
    except (urllib.error.URLError, TimeoutError) as e:
        return {'code': -1, 'msg': str(e)}


def token():
    if _tok['v'] and time.time() < _tok['exp'] - 300:
        return _tok['v']
    d = _call('POST', '/auth/v3/tenant_access_token/internal', {'app_id': S.app_id, 'app_secret': _secret()}, auth=False)
    if d.get('code') != 0:
        raise RuntimeError(f"Lark 令牌获取失败：{d.get('code')} {d.get('msg')}")
    _tok['v'], _tok['exp'] = d['tenant_access_token'], time.time() + int(d.get('expire', 3600))
    return _tok['v']


def send_card(card):
    d = _call('POST', '/im/v1/messages?receive_id_type=open_id',
              {'receive_id': _me_open_id(), 'msg_type': 'interactive', 'content': json.dumps(card, ensure_ascii=False)})
    err = None if d.get('code') == 0 else f"{d.get('code')} {d.get('msg')}"
    if err:
        print(f"{time.strftime('%F %T')} Lark 卡片发送失败：{err}", file=sys.stderr, flush=True)
    return (d.get('data') or {}).get('message_id'), err


def send_text(text):
    """主动给我私聊发一条文字（托管 B 的小结用）。"""
    d = _call('POST', '/im/v1/messages?receive_id_type=open_id',
              {'receive_id': _me_open_id(), 'msg_type': 'text', 'content': json.dumps({'text': text}, ensure_ascii=False)})
    if d.get('code') != 0:
        raise RuntimeError(f"{d.get('code')} {d.get('msg')}")
    return (d.get('data') or {}).get('message_id')


def hosted_report(core, hours=1.0):
    from datetime import timedelta
    lv = core.hosted_level()
    state = {'': '没在托管', 'safe': '托管 b（只整理，不替你发消息）', 'full': '全权托管 B'}[lv]
    since = (core.now() - timedelta(hours=hours)).strftime('%Y-%m-%d %H:%M')
    head, lines, cnt = core.hosted_digest(since)
    span = f'{hours:g} 小时'
    if not cnt and not lines:
        return f'现在：{state}。过去 {span}没有自动做任何事。'
    return f'现在：{state}。过去 {span}：{head}\n' + '\n'.join(lines[:40]) + ('\n……' if len(lines) > 40 else '')


def _reply(mid, msg_type, content, thread):
    body = {'msg_type': msg_type, 'content': json.dumps(content, ensure_ascii=False)}
    if thread:
        body['reply_in_thread'] = True
    return _call('POST', f'/im/v1/messages/{mid}/reply', body)


def reply_text(mid, text, thread=False):
    d = _reply(mid, 'text', {'text': text}, thread)
    if d.get('code') != 0:      # 原消息不可回复时退回直接发
        err = f"{d.get('code')} {d.get('msg')}"
        print(f"{time.strftime('%F %T')} Lark 回复失败（{mid}）：{err}；尝试直接发送", file=sys.stderr, flush=True)
        fallback = _call('POST', '/im/v1/messages?receive_id_type=open_id',
                         {'receive_id': _me_open_id(), 'msg_type': 'text',
                          'content': json.dumps({'text': text}, ensure_ascii=False)})
        if fallback.get('code') != 0:
            print(f"{time.strftime('%F %T')} Lark 直接发送回复也失败（{mid}）："
                  f"{fallback.get('code')} {fallback.get('msg')}", file=sys.stderr, flush=True)


def reply_card(mid, card, thread=False):
    d = _reply(mid, 'interactive', card, thread)
    if d.get('code') == 0:
        return d['data']['message_id'], None
    return send_card(card)


def patch_card(mid, card):
    d = _call('PATCH', f'/im/v1/messages/{mid}', {'content': json.dumps(card, ensure_ascii=False)})
    err = None if d.get('code') == 0 else f"{d.get('code')} {d.get('msg')}"
    if err:
        print(f"{time.strftime('%F %T')} Lark 卡片更新失败（{mid}）：{err}", file=sys.stderr, flush=True)
    return err


# ---------------- 卡片 ----------------
PRI_TEMPLATE = {'P0': 'red', 'P1': 'orange', 'P2': 'blue'}


def md_safe(s, n=600):
    s = str(s or '').replace('<', '＜').replace('>', '＞')
    return s if len(s) <= n else s[:n] + '…'


def post_md(a, n, md=True):
    """A held post's review text for a card: never silently cut — past `n` characters it ends with a line saying
    the text was cut and that the dbox review page (or `dbox held <id>`) has all of it."""
    from .postgate import clip
    text = clip(a.get('text') or '', n, a.get('id'))
    return text.replace('<', '＜').replace('>', '＞') if md else text


def _block(md, bg='grey'):
    return {'tag': 'column_set', 'background_style': bg, 'columns': [
        {'tag': 'column', 'width': 'weighted', 'weight': 1, 'padding': '8px 12px 8px 12px',
         'elements': [{'tag': 'markdown', 'content': md}]}]}


def _card(title, subtitle, template, icon, elements):
    return {'schema': '2.0', 'config': {'update_multi': True, 'width_mode': 'default'},
            'header': {'title': {'tag': 'plain_text', 'content': title[:80]},
                       'subtitle': {'tag': 'plain_text', 'content': subtitle[:80]},
                       'template': template, 'icon': {'tag': 'standard_icon', 'token': icon}},
            'body': {'elements': elements}}


def _item_links(it, n=3):
    """事项上能直接点开的链接：Lark 会话/话题、Jira、PR 等。「标签 https://…」格式。"""
    out = []
    for l in it.get('links') or []:
        m = re.search(r'(https?://\S+)', str(l))
        if m:
            lab = str(l)[:m.start()].strip() or '链接'
            out.append(f"[{md_safe(lab, 24)}]({m.group(1)})")
    for w in it.get('watch') or []:
        if w.get('type') == 'jira' and w.get('key') and ensure().jira_base:
            out.append(f"[Jira {w['key']}]({S.jira_base}/browse/{w['key']})")
        elif w.get('type') == 'gh_pr' and w.get('repo'):
            out.append(f"[{w['repo'].split('/')[-1]}#{w['number']}](https://github.com/{w['repo']}/pull/{w['number']})")
    return list(dict.fromkeys(out))[:n]


def _intro(it, gen=None):
    """卡片开头的「这是什么事」：摘要（agent 出选项时写的来龙去脉）> 背景 > 下一步，外加来源和链接。"""
    text = (gen or {}).get('summary') or it.get('context') or it.get('next') or ''
    rows = ['**这件事**\n' + md_safe(text, 260)]
    meta = [x for x in [it.get('who', ''), (it.get('kind') or '')] if x]
    links = _item_links(it)
    if meta or links:
        rows.append("<font color='grey'>" + ' · '.join(md_safe(x, 40) for x in meta) + '</font>' +
                    ((' · ' if meta else '') + ' · '.join(links) if links else ''))
    return _block('\n'.join(rows), 'grey')


def decision_card(core, it, gen):
    due = f" · 截止 {it['due']}" if it.get('due') else ''
    sub = f"{it['priority']} · {core.STATUS_LABEL.get(it['status'], it['status'])}{due}"
    opts = gen.get('options') or []
    lines = []
    for k, o in enumerate(opts, 1):
        lines.append(f"**{k}. {md_safe(o['label'], 80)}**")
        if o.get('why'):
            lines.append(f"<font color='grey'>{md_safe(o['why'], 160)}</font>")
        for a in o.get('actions') or []:
            if a.get('type') == 'post':     # 待审外发：卡片有长度上限，超过就明说截断、去 dbox 审阅页看全文
                lines.append(post_md(a, 2000))
    lines.append("**0. 关闭此项**")
    lines.append("<font color='grey'>这件事不用再管了，直接关闭（不发任何消息，可在终端里恢复）</font>")
    els = [_intro(it, gen), _block('**现在卡在哪**\n' + md_safe(gen.get('situation') or it.get('next'), 500), 'default')]
    els.append({'tag': 'markdown', 'content': '\n'.join(lines)})
    els.append({'tag': 'markdown', 'content': "<font color='grey'>在这张卡下面**回复到话题**：「1」直接执行第 1 个 · 「0」关闭此项 · 「停止」停掉正在跑的 agent · 或直接写你的决定</font>"})
    return _card(f"{it['id']} · {it['title']}", sub, PRI_TEMPLATE.get(it['priority'], 'blue'), 'robot_outlined', els)


def handled_card(it, label, result):
    return _card(f"{it['id']} · {it['title']}", f"✓ 已处理 · {conf.stamp(None, '%m-%d %H:%M')}", 'green', 'done_outlined',
                 [_block(f"**{md_safe(label, 80)}**\n<font color='grey'>{md_safe(result, 300)}</font>")])


# ---------------- 存储（agent.db） ----------------
def _db(ag):
    c = sqlite3.connect(ag.db_path(), timeout=30)
    c.execute('CREATE TABLE IF NOT EXISTS lark_cards (item_id TEXT, gid INTEGER, message_id TEXT, sent_at TEXT, '
              'state TEXT DEFAULT "open", PRIMARY KEY (item_id, gid))')
    c.execute('CREATE TABLE IF NOT EXISTS lark_pending (id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT, card_mid TEXT, '
              'options_json TEXT, origin TEXT, created_at REAL, state TEXT DEFAULT "open")')
    c.execute('CREATE TABLE IF NOT EXISTS lark_msgs (message_id TEXT PRIMARY KEY, at REAL)')
    return c


# ---------------- 推送时间窗 ----------------
# 主动推送只在「工作时间以外」：工作日 [lark] quiet_from–quiet_to 不推（那时人在电脑前用终端），
# 周六日、假日（[lark] holiday_calendar 里标了 holiday_tag 的日子）全天推。点名要的和对消息的回复不受限。
def _hm(text):
    m = re.fullmatch(r'\s*(\d{1,2}):(\d{2})\s*', str(text or ''))
    return (int(m.group(1)), int(m.group(2))) if m else None


def quiet_window():
    st = ensure()
    if not (st.quiet_from or st.quiet_to):
        return None
    a, b = _hm(st.quiet_from), _hm(st.quiet_to)
    if not (a and b):
        raise NotConfigured(f'[lark] quiet_from / quiet_to 要写成 HH:MM（现在是 {st.quiet_from!r} / {st.quiet_to!r}）')
    return a, b


def cn_holidays(core, max_age_h=24):
    """从 [lark] holiday_calendar 取标题以「(TAG)」开头、TAG 含 holiday_tag 的日期，缓存一天；取不到就用旧缓存。"""
    from datetime import datetime, timedelta
    st = ensure()
    if not (st.holiday_calendar and st.holiday_tag):
        return set()
    try:
        cache = json.load(open(st.holiday_file))
    except (OSError, ValueError):
        cache = {}
    if cache.get('fetched') and time.time() - cache['fetched'] < max_age_h * 3600:
        return set(cache.get('dates') or [])
    dates, ok = set(), True
    d0 = datetime.now(conf.tz()) - timedelta(days=7)
    for _ in range(5):                                   # 接口单次最多约 40 天，取 5 段约 5 个月
        d1 = d0 + timedelta(days=30)
        out, _ = core.run([st.lark_cli, 'calendar', 'events', 'instance_view', '--as', 'user', '--params',
                           json.dumps({'calendar_id': st.holiday_calendar, 'start_time': str(int(d0.timestamp())),
                                       'end_time': str(int(d1.timestamp()))})], timeout=30)
        d = core.jload(out) or {}
        if not d.get('ok', False) and 'data' not in d:
            ok = False
            break
        for e in (d.get('data') or {}).get('items') or []:
            tag = re.match(r'^\s*\(([^)]*)\)', e.get('summary') or '')
            if not tag or st.holiday_tag not in re.split(r'[\s,&/]+', tag.group(1).upper()):
                continue
            s, t = (e.get('start_time') or {}).get('date'), (e.get('end_time') or {}).get('date')
            if not s:
                continue
            day = datetime.strptime(s, '%Y-%m-%d')
            end = datetime.strptime(t, '%Y-%m-%d') if t else day + timedelta(days=1)
            while day < end:
                dates.add(day.strftime('%Y-%m-%d'))
                day += timedelta(days=1)
        d0 = d1
    if not ok:
        return set(cache.get('dates') or [])
    os.makedirs(st.box, exist_ok=True)
    json.dump({'fetched': time.time(), 'dates': sorted(dates)}, open(st.holiday_file, 'w'))
    return dates


def push_allowed(core, now=None):
    """返回 (能不能推, 原因)。"""
    n = now or core.now()
    win = quiet_window()
    if not win:
        return True, '没有配置免打扰时段'
    if n.weekday() >= 5:
        return True, '周末'
    if n.strftime('%Y-%m-%d') in cn_holidays(core):
        return True, '假日'
    qf, qt = win
    if qf <= (n.hour, n.minute) < qt:
        return False, f'工作日 {qf[0]}:{qf[1]:02d}–{qt[0]}:{qt[1]:02d} 不推送'
    return True, '工作时间以外'


# ---------------- 推送 ----------------
def push(core=None, ag=None, limit=PUSH_MAX, only=None, quiet=False, force=False, return_errors=False, dry=False):
    """「轮到我」且当前现状已有选项、这组选项还没推过的事项 → 推卡片。
    only=我点名要的事项：不受推送时间窗限制。默认返回推出的事项编号；return_errors=True 时附带失败明细。
    dry=True：只列出会推哪几张，不发、不记账（不需要 [me] lark_open_id）。
    """
    core = core or load_core()
    if not dry:
        _me_open_id()                    # 没配置收件人就直接报错，什么也不发
    ag = ag or core.load_agent()
    if not only and not force:
        allowed, why = push_allowed(core)
        if not allowed:
            if not quiet:
                print(f'没有推送：{why}')
            return ([], []) if return_errors else []
    db = core.load()
    ag.runs_list()                       # 先收掉进程已经没了的执行，分类才准
    bk = ag.buckets(db['items'])         # 「轮到我」用和界面同一个判断（dbox/bucket.py）
    sent = []
    failures = []
    with _db(ag) as c:
        cands = []
        for it in db['items']:
            if only and it['id'] not in only:
                continue
            if not only and bk.get(it['id']) != 'todo':
                continue
            gen = ag.cache_get(it['id'], ag.basis(it))
            if not gen or not gen.get('options'):
                continue
            if not only and c.execute('SELECT 1 FROM lark_cards WHERE item_id=? AND gid=?', (it['id'], gen['gid'])).fetchone():
                continue
            cands.append((it, gen))
        cands.sort(key=lambda x: (core.PRI_ORDER[x[0]['priority']], x[0].get('due') or '9999', x[0]['id']))
        for it, gen in cands[:limit]:
            if dry:
                sent.append(it['id'])
                if not quiet:
                    print(f"{it['id']} 会推送：{it['title'][:60]}（选项 {len(gen['options'])} 个，gid {gen['gid']}）")
                continue
            mid, err = send_card(decision_card(core, it, gen))
            if err:
                failures.append((it['id'], err))
                if not quiet:
                    print(f"{it['id']} 推送失败：{err}")
                continue
            c.execute('INSERT OR REPLACE INTO lark_cards VALUES (?,?,?,?,?)', (it['id'], gen['gid'], mid, core.ts(), 'open'))
            sent.append(it['id'])
    if not quiet:
        print(f"{'演练：会推送' if dry else '推送'} {len(sent)} 张：{' '.join(sent) or '无'}（候选 {len(cands)}，失败 {len(failures)}）")
    return (sent, failures) if return_errors else sent


def refresh_and_push(core, ag, limit=10, regen=6):
    """我主动要的「刷新」：拉一轮新消息、给缺选项的「轮到我」事项出选项，再不受时间窗地推卡。返回说明文字。"""
    try:
        r = subprocess.run(ensure().dbox_argv('refresh'), capture_output=True, text=True, env=S.env(), timeout=900)
    except Exception as e:  # noqa: BLE001
        print(f"{time.strftime('%F %T')} dbox refresh 启动失败：{e!r}", file=sys.stderr, flush=True)
        raise
    stderr = (r.stderr or '').strip()
    if r.returncode != 0:
        detail = stderr or (r.stdout or '').strip() or f'退出码 {r.returncode}'
        print(f"{time.strftime('%F %T')} dbox refresh 失败（退出码 {r.returncode}）：{detail[:1000]}",
              file=sys.stderr, flush=True)
        raise RuntimeError(f'dbox refresh 失败（退出码 {r.returncode}）：{detail[:300]}')
    if stderr:
        print(f"{time.strftime('%F %T')} dbox refresh 警告：{stderr[:1000]}", file=sys.stderr, flush=True)
    changed = (r.stdout or '').strip().splitlines()[-1:] or ['刷新完成']
    warns = [ln for ln in (r.stdout or '').splitlines() if ln.startswith('⚠')]   # 如认不出我在 Lark 上的身份
    try:
        ok, n, errs = ag.pregenerate(core, limit=regen, min_gap_min=0)   # 我主动刷新，不受间隔限制
        sent, push_errors = push(core, ag, limit=limit, quiet=True, force=True, return_errors=True)
    except Exception as e:  # noqa: BLE001
        print(f"{time.strftime('%F %T')} 刷新后补选项/推卡失败：{e!r}", file=sys.stderr, flush=True)
        raise
    msg = ''.join(w + '\n' for w in warns) + f"{changed[0]}；补出选项 {ok}/{n}" + (f"（失败 {len(errs)}）" if errs else '')
    if sent:
        msg += f"；推送 {len(sent)} 张：{' '.join(sent)}"
    if push_errors:
        msg += '；推送失败：' + '、'.join(f'{iid}（{err}）' for iid, err in push_errors[:5])
    if not sent and not push_errors:
        msg += '；没有需要推送的新卡片'
    return msg


def latest_card(ag, iid):
    with _db(ag) as c:
        return c.execute('SELECT gid, message_id FROM lark_cards WHERE item_id=? ORDER BY sent_at DESC, rowid DESC LIMIT 1',
                         (iid,)).fetchone()


def gen_by_id(ag, gid):
    with sqlite3.connect(ag.db_path()) as c:
        row = c.execute('SELECT options_json, summary, situation FROM generations WHERE id=?', (gid,)).fetchone()
    return {'options': json.loads(row[0]), 'summary': row[1], 'situation': row[2]} if row else None


# ---------------- 执行（与界面里按 y 的逻辑一致） ----------------
def _mark_failed(core, iid, o, why, surface):
    """执行失败：记一笔，并把事项放回「轮到我」——发不出去就不是在等对方（用户 12-04）。"""
    try:
        with core.locked(timeout=600):
            db = core.load()
            x = core.find(db, iid)
            if not x:
                return
            h = x.setdefault('history', [])
            h.append({'at': core.ts(), 'by': 'dbox', 'note': f"执行失败（{surface}）：{o.get('label', '')}：{str(why)[:200]}"})
            if x['status'] in ('waiting', 'snoozed'):
                h.append({'at': core.ts(), 'by': 'dbox',
                          'note': f"{core.STATUS_LABEL[x['status']]} → 轮到我：选项没执行成功，要你处理"})
                x['status'] = 'todo'
                x.pop('snooze_until', None)
                x.pop('snooze_from', None)
            x['unread'] = True
            core.save(db)
    except Exception:  # noqa: BLE001 - 记失败本身出错不能盖掉原来的失败原因
        pass


PRECHECK_REPEAT_S = 86400       # 这么久内同一个前提第二次没满足，就改成补好后自动继续
AUTO_CONTINUE_MAX_S = 3 * 86400  # 自动继续最多等这么久，过了放回「轮到我」


def _age_s(core, stamp):
    try:
        then = datetime.strptime(str(stamp), '%Y-%m-%d %H:%M')
    except ValueError:
        return float('inf')
    return (core.now().replace(tzinfo=None) - then).total_seconds()


def _park(core, x, o, what, surface, why):
    """把选项挂起：事项进「等对方」，后台核对前提，满足了自动执行（12-11）。"""
    x['auto_continue'] = {'label': o['label'], 'actions': o['actions'], 'precheck': o['precheck'],
                          'since': core.ts(), 'surface': surface}
    x.pop('precheck_miss', None)
    if x['status'] != 'waiting':
        x['status'] = 'waiting'
        x.pop('snooze_until', None)
        x.pop('snooze_from', None)
    x['next'], x['next_by'] = f'补好后自动继续：{what}（每 2 分钟核对一次）'[:160], 'kan'
    x['unread'] = False
    x.setdefault('history', []).append({'at': core.ts(), 'by': 'kan', 'note':
        f"选了「{o['label']}」（{surface}），{why}：{what}。改成补好后自动继续，没有派 agent"})


def _precheck_gate(core, ag, iid, o, surface):
    """选项写了 precheck（「我已在本机做完 X」）：先在本机核对，没做完就不派 agent。
    返回 None=前提已满足，照常执行；否则返回 (ok, 说明)。同一前提连着第二次没满足，改成补好后自动继续。"""
    pc = ag.clean_precheck(o.get('precheck'))
    if not pc:
        return None
    miss = ag.precheck_missing(pc)
    if not miss:
        return None
    what = '；'.join(miss)
    hint = pc['hint'].rstrip('。.') + '。' if pc.get('hint') else ''
    key = json.dumps([sorted(pc['keychain']), sorted(pc['paths'])])
    o = dict(o, precheck=pc)
    with core.locked(timeout=600):
        db = core.load()
        x = next((z for z in db['items'] if z['id'] == iid), None)
        if x is None:
            return False, f'{iid} 已不存在'
        prev = x.get('precheck_miss') or {}
        park = bool(o.get('auto_continue')) or (prev.get('key') == key and _age_s(core, prev.get('at')) < PRECHECK_REPEAT_S)
        if park:
            _park(core, x, o, what, surface, '前提还没满足' if o.get('auto_continue') else '前提第二次没满足')
        else:
            x['precheck_miss'] = {'key': key, 'at': core.ts()}
            x.setdefault('history', []).append({'at': core.ts(), 'by': 'kan', 'note':
                f"选了「{o['label']}」（{surface}），但前提还没满足：{what}。没有派 agent"})
        core.save(db)
    if park:
        ag.consume_suggestions(iid)
        return True, f'前提还没满足（{what}），没有派 agent；已放进「等对方」，补好后 2 分钟内自动继续。{hint}'
    return False, f'没有派 agent，前提还没满足：{what}。{hint}再选一次同样的选项，会改成补好后自动继续'


def execute(core, ag, iid, o, origin=None, manual=False, surface='Lark'):
    """返回 (ok, 结果说明)。回复以我身份经 lark-cli 发；其余写决策箱；run 派 agent。
    回复没发出去时什么动作都不做，并把事项放回「轮到我」。
    选项带 precheck 时先在本机核对前提，没满足就不执行（见 _precheck_gate）。"""
    if o.get('precheck'):
        gate = _precheck_gate(core, ag or core.load_agent(), iid, o, surface)
        if gate is not None:
            return gate
    ok, res = _execute(core, ag, iid, o, origin, manual, surface)
    if not ok:
        _mark_failed(core, iid, o, res[len('EXTERNAL:'):] if str(res).startswith('EXTERNAL:') else res, surface)
    else:
        # 选了一项、做完了：这组选项就用过了，界面/卡片不再拿它当「选一个动作」（已发的回复还挂着让你选）
        try:
            (ag or core.load_agent()).consume_suggestions(iid)
        except Exception as e:  # noqa: BLE001 - 动作已经做完，标记选项用过失败不能把执行报成失败
            print(f"{core.ts()} {iid} 标记选项已用过失败：{type(e).__name__}: {e}", file=sys.stderr)
    return ok, res


def _apply_action(core, x, a, iid, notes):
    """把一个非 run 动作写进事项 x，并往 notes 里记一句。动作写坏时抛异常（由调用方记成失败说明）。"""
    t = a['type']
    if t == 'reply':
        where = f"到 {a['item']} 的话题" if a.get('item') and a['item'] != iid else ''
        notes.append(f"已在 Lark 回复{where}（{a.get('_info')}）：{a['text'][:120]}")
    elif t == 'status':
        if a['to'] not in core.STATUS_LABEL:
            raise ValueError(f"不认识的状态 {a['to']!r}")
        notes.append(f"{core.STATUS_LABEL[x['status']]} → {core.STATUS_LABEL[a['to']]}")
        x['status'] = a['to']
    elif t == 'snooze':
        until = core.parse_until(a['text'], strict=False)
        if until:
            if x['status'] != 'snoozed':
                x['snooze_from'] = x['status']
            x['status'], x['snooze_until'] = 'snoozed', until
            x.pop('snooze_by', None)
            notes.append(f'暂缓到 {until}')
        else:
            notes.append(f"想暂缓到「{a['text']}」但时间没认出来，没有暂缓")
    elif t in ('post', 'post_drop'):
        notes.append(a.get('_info') or t)
    elif t == 'note':
        notes.append(a['text'])
    elif t == 'next':
        x['next'], x['next_by'] = a['text'], 'kan'
        notes.append(f"下一步 = {a['text']}")
    elif t == 'priority':
        x['priority'] = a['to']
        notes.append(f"优先级 = {a['to']}")
    elif t == 'due':
        x['due'] = a['text']
        notes.append(f"截止 = {a['text']}")


def _execute(core, ag, iid, o, origin=None, manual=False, surface='Lark'):
    db = core.load()
    it = core.find(db, iid)
    tgt = core.reply_target(it)
    acts = [dict(a) for a in o['actions']]
    infos, cross = [], []
    from . import postgate
    for a in acts:              # 审过的外发：按暂存的原命令发出（engine/postgate.py）；发不出就什么都不做
        if a['type'] == 'post':
            ok, info = postgate.release(int(a.get('id') or 0))
            if not ok:
                return False, f"待审外发 #{a.get('id')} 没发出，其余动作也没执行：{info}"
            a['_info'] = info
        elif a['type'] == 'post_drop':
            a['_info'] = f"放弃了 {postgate.drop(item=iid)} 条待审外发"
    for a in acts:
        if a['type'] != 'reply':
            continue
        if manual:                      # 外部群发不了，我已经自己发出
            a['_info'] = f'{S.me_name} 手动发送'
            continue
        target = core.reply_target_for(it, a['text']) if tgt else tgt
        if a.get('item') and a['item'] != iid:
            other = next((x for x in db['items'] if x['id'] == a['item']), None)
            target = core.reply_target_for(other, a['text']) if other else None
        if not target:
            return False, '回复目标找不到可回复的话题，没有执行任何动作'
        ok, info, via = core.send_reply_any(target, a['text'], a.get('files') or ())
        if not ok:
            # 网页版也没发出（例如 Chrome 里 Lark 登录失效）→ 退回「我自己发、回「已发」」
            return False, 'EXTERNAL:' + str(info)[:200] if via == 'web' else f'发送失败，其余动作也没执行：{info}'
        a['_info'] = info
        infos.append(info)
        if a.get('item') and a['item'] != iid:   # 回复挂在别的事项上；不能用 target is not tgt 判断，reply_target_for 每次返回新对象
            cross.append((a['item'], info, a['text']))
    notes = [f"采纳决策（{surface}）：{o['label']}" + (f"（你写的：{origin[:80]}）" if origin else '')]
    gone = False
    failed = []
    with core.locked(timeout=600):
        db = core.load()
        x = next((z for z in db['items'] if z['id'] == iid), None)
        if x is None:          # 回复已发出，本事项却在这期间被删：别的事项的记录照常落盘
            gone = True
        else:
            for a in acts:
                # 回复已经发出去了：单个动作写坏（缺字段、状态名不认识）只记一条失败说明，其余照常落盘
                try:
                    _apply_action(core, x, a, iid, notes)
                except Exception as e:  # noqa: BLE001
                    why = f"{a.get('type')}（{type(e).__name__}: {str(e)[:120]}）"
                    failed.append(why)
                    notes.append(f"动作 {a.get('type')} 没执行：{type(e).__name__}: {str(e)[:120]}")
            # 已经选了别的（或前提已满足）：之前挂着的自动继续和没满足的记录都作废
            x.pop('auto_continue', None)
            x.pop('precheck_miss', None)
            # 有动作没执行：让事项回到「轮到我」并标未读，界面/卡片上看得见；否则照常算我看过了
            x['unread'] = bool(failed)
            if failed and x['status'] in ('waiting', 'snoozed'):
                notes.append(f"{core.STATUS_LABEL[x['status']]} → {core.STATUS_LABEL['todo']}：有动作没执行，回来看一下")
                x['status'] = 'todo'
                x.pop('snooze_until', None)
            for n in notes:
                x.setdefault('history', []).append({'at': core.ts(), 'by': 'kan', 'note': n})
        for oid, oinfo, otext in cross:
            y = next((z for z in db['items'] if z['id'] == oid), None)
            if y is None:   # 回复已发出，那个事项却在这期间被删：本事项的状态照常落盘
                if x is not None:
                    x.setdefault('history', []).append({'at': core.ts(), 'by': 'kan', 'note': f"回复挂的 {oid} 已不存在，没有记到它的历史"})
                continue
            y.setdefault('history', []).append({'at': core.ts(), 'by': 'kan', 'note': f"从 {iid} 回复了本话题（{oinfo}）：{otext[:120]}"})
        core.save(db)
        it = x
    if gone:
        return True, f"已执行：{o['label']}；已在 Lark 发出 {len(infos)} 条回复；{iid} 已不存在，其余动作和历史没有记"
    rids = []
    for a in acts:
        if a['type'] != 'run':
            continue
        others, _ = ag.others_text(db['items'], it, core.reply_target, a['text'])
        prompt = ag.build_run_prompt(it, a['text'], bool(tgt), (tgt or {}).get('label', ''),
                                     core.now().strftime('%Y-%m-%d %H:%M（%a）'), others)
        rid = ag.run_create(iid, a['text'], prompt, core.ts())
        ag.launch_run(rid)
        rids.append(rid)
        with core.locked(timeout=600):
            db2 = core.load()
            x2 = next((z for z in db2['items'] if z['id'] == iid), None)
            if x2 is None:      # run 已经派出去了：事项这期间被删，只是记不了历史，不能把执行报成失败
                print(f"{core.ts()} {iid} 已不存在，run {rid} 的派出记录没有写进历史", file=sys.stderr)
                continue
            x2.setdefault('history', []).append(
                {'at': core.ts(), 'by': 'kan', 'note': f"交给 agent 执行（run {rid}，{ag.run_model(a['text']) or '默认模型'}，来自 {surface}）：{a['text'][:150]}"})
            core.save(db2)
    res = f"已执行：{o['label']}"
    if failed:
        res += f"；{len(failed)} 个动作没执行：{'；'.join(failed)}"
    if infos:
        res += f"；已在 Lark 发出 {len(infos)} 条回复"
    if rids:
        res += f"；已派 agent 后台执行（run {', '.join(map(str, rids))}），完成后报告进决策箱"
    if infos or cross:
        threading.Thread(target=lambda: core.run(S.dbox_argv('refresh', iid, *[c_[0] for c_ in cross]), timeout=300),
                         daemon=True).start()
    return True, res


# ---------------- 私聊指令 ----------------
HELP = ("决策箱用法：在某张事项卡片下面「回复到话题」——\n"
        "· 1 / 2 / 3 —— 直接执行卡片上的第几个选项\n"
        "· 0 —— 直接关闭此项（不发消息）\n"
        "· 直接写你的决定 —— agent 落成动作后直接执行\n"
        "· 停止 —— 立刻停掉这一项正在跑的 agent，回报已做的步骤和影响范围\n"
        "在主聊天里：「停止」停掉全部正在跑的 agent · 「搜索 关键词」找事项（跨全部状态）· 「推送」立刻推有新选项的卡 · 「刷新」先拉新消息、补出选项再推 · 「D12」推那一项的卡片 · 「列表」看轮到你的事项 · 「托管」/「托管 3h」看托管期间做了什么。")


def _open_pending(ag, iid=None):
    q = 'SELECT id, item_id, card_mid, options_json, origin, created_at FROM lark_pending WHERE state="open"'
    args = ()
    if iid:
        q, args = q + ' AND item_id=?', (iid,)
    with _db(ag) as c:
        row = c.execute(q + ' ORDER BY id DESC LIMIT 1', args).fetchone()
    if not row or time.time() - row[5] > PENDING_TTL_MIN * 60:
        return None
    return {'id': row[0], 'item_id': row[1], 'card_mid': row[2], 'options': json.loads(row[3]), 'origin': row[4]}


def _set_pending(ag, iid, card_mid, opts, origin):
    with _db(ag) as c:          # 每个事项各自一份待选（两种理解 / 外部群草稿），不同话题互不干扰
        c.execute('UPDATE lark_pending SET state="superseded" WHERE state="open" AND item_id=?', (iid,))
        c.execute('INSERT INTO lark_pending(item_id, card_mid, options_json, origin, created_at) VALUES (?,?,?,?,?)',
                  (iid, card_mid, json.dumps(opts, ensure_ascii=False), origin, time.time()))


def _clear_pending(ag, iid):
    with _db(ag) as c:
        c.execute('UPDATE lark_pending SET state="superseded" WHERE state="open" AND item_id=?', (iid,))


def _close_pending(ag, pid, state):
    with _db(ag) as c:
        c.execute('UPDATE lark_pending SET state=? WHERE id=?', (state, pid))


def _search_text(i):
    """与终端搜索同一口径：编号、标题、相关人、背景、下一步、链接、跟踪点、最近消息、处理记录。"""
    parts = [i['id'], i['title'], i.get('who', ''), i.get('context', ''), i.get('next', ''), i.get('kind', '')]
    parts += [str(x) for x in i.get('links') or []]
    parts += [json.dumps(w, ensure_ascii=False) for w in i.get('watch') or []]
    for k_, st in (i.get('watch_state') or {}).items():
        parts += [k_, st.get('label', ''), st.get('summary', '')]
        parts += [f"{m.get('who', '')} {m.get('text', '')}" for m in st.get('recent') or []]
    parts += [h.get('note', '') for h in i.get('history') or []]
    return ' '.join(p for p in parts if p).lower()


def item_of_thread(ag, root):
    """我在哪张卡的话题里回复 → 那张卡对应的事项。"""
    if not root:
        return None
    with _db(ag) as c:
        row = c.execute('SELECT item_id FROM lark_cards WHERE message_id=?', (root,)).fetchone() or \
            c.execute('SELECT item_id FROM lark_pending WHERE card_mid=?', (root,)).fetchone()
    return row[0] if row else None


def handle(core, ag, mid, text, root=None):
    """mid=我这条消息；root=它所在话题的根消息（在卡片下回复时就是那张卡）。"""
    text = (text or '').strip()
    db = core.load()
    ids = {i['id'].upper(): i['id'] for i in db['items']}
    t_iid = item_of_thread(ag, root)
    m = re.match(r'^\s*(d\d+)\s*[:：,，]?\s*(.*)$', text, re.I | re.S)
    if m and m.group(1).upper() in ids:
        iid, rest = ids[m.group(1).upper()], m.group(2).strip()
    else:
        iid, rest = t_iid, text
    # 回到哪里：在话题里说的就回在话题里；在主聊天点名某项时，回到那一项卡片的话题里
    if root:
        anchor, thread = mid, True
    else:
        lc0 = latest_card(ag, iid) if iid else None
        anchor, thread = (lc0[1], True) if lc0 else (mid, False)

    def say(t):
        reply_text(anchor, t, thread)

    def card(c_):
        return reply_card(anchor, c_, thread)

    ms = re.match(r'^\s*(搜索|搜|找|search)\s+(.+)$', text, re.I | re.S)
    if ms:
        terms = [t for t in ms.group(2).lower().split() if t]
        hits = [i for i in db['items'] if all(t in _search_text(i) for t in terms)]
        order = {'todo': 0, 'waiting': 1, 'snoozed': 2, 'done': 3, 'archived': 4}
        hits.sort(key=lambda i: (order.get(i['status'], 9), core.PRI_ORDER.get(i['priority'], 9), i['id']))
        if not hits:
            return reply_text(mid, f"没搜到「{ms.group(2).strip()}」（编号/标题/人名/Jira 单号/PR/消息/处理记录都搜过了）。")
        lines = [f"{i['id']} {i['priority']} [{core.STATUS_LABEL.get(i['status'], i['status'])}] {i['title'][:34]}" for i in hits[:15]]
        more = f"\n……还有 {len(hits) - 15} 项，加关键词缩小范围" if len(hits) > 15 else ''
        return reply_text(mid, f"搜到 {len(hits)} 项：\n" + '\n'.join(lines) + more + '\n\n回「D编号」把那一项的卡片推过来。')
    mh = re.fullmatch(r'\s*(?:托管|hosted)(?:记录)?\s*(\d+(?:\.\d+)?)?\s*(h|小时|d|天)?\s*', text, re.I)
    if mh:
        n = float(mh.group(1) or 1)
        hours = n * 24 if (mh.group(2) or '').lower() in ('d', '天') else n
        return reply_text(mid, hosted_report(core, min(hours, 24 * 14)))
    if re.fullmatch(r'\s*(推送|push)\s*', text, re.I):
        sent = push(core, ag, limit=10, quiet=True, force=True)
        return reply_text(mid, f"推送 {len(sent)} 张：{' '.join(sent)}" if sent else '没有需要推送的新卡片（「轮到我」的事项要么已推过当前这组选项，要么还没出选项；回「刷新」会先拉新消息、补出选项再推）。')
    if re.fullmatch(r'\s*(刷新|refresh)\s*', text, re.I):
        reply_text(mid, '正在刷新：拉新消息、给缺选项的事项出选项，再推卡，约 1–3 分钟…')
        try:
            return reply_text(mid, refresh_and_push(core, ag))
        except Exception as e:  # noqa: BLE001
            print(f"{time.strftime('%F %T')} 刷新指令失败（{mid}）：{e!r}", file=sys.stderr, flush=True)
            return reply_text(mid, f'刷新出错：{e}')
    if STOP_WORD.match(rest if iid else text):
        if root and not iid:
            return reply_text(mid, '找不到这个话题对应的事项，没有停止任何执行。在私聊主界面发「停止」会停掉全部。')
        return say(stop_report(core, ag, iid))

    if re.match(r'^已发\s*$', rest if iid else text):   # 外部群：我自己发出后回「已发」，再做其余动作
        p = _open_pending(ag, iid) if iid else None
        if not p or len(p['options']) != 1:
            return say('没有等你自己发出的草稿。')
        return _run(core, ag, p['item_id'], p['options'][0], p['origin'], say, pend=p, manual=True)

    if re.match(r'^(取消|算了|cancel)\s*$', rest if iid else text, re.I):
        p = _open_pending(ag, iid) if iid else None
        if p:
            _close_pending(ag, p['id'], 'cancelled')
        return say('已取消，没有执行任何动作。' if p else '没有待选的动作。')

    if not iid:
        if re.match(r'^(列表|list|ls)\s*$', text, re.I):
            bk = ag.buckets(db['items'])
            todo = sorted([i for i in db['items'] if bk.get(i['id']) == 'todo'],
                          key=lambda i: (core.PRI_ORDER[i['priority']], i.get('due') or '9999'))
            lines = [f"{i['id']} {i['priority']} {i['title'][:30]}" + (f"（截止 {i['due']}）" if i.get('due') else '') for i in todo[:25]]
            return say(f"轮到你的 {len(todo)} 项：\n" + '\n'.join(lines) + '\n\n回「D编号」把那一项的卡片推过来。')
        bad = f"找不到事项 {m.group(1).upper()}。\n\n" if (m := re.match(r'^\s*(d\d+)', text, re.I)) else ''
        return say(bad + HELP)

    it = core.find(db, iid)
    tgt = core.reply_target(it)
    label = (tgt or {}).get('label', '')

    if not rest:
        sent = push(core, ag, limit=1, only=[iid], quiet=True)
        if not sent:
            say(f"{iid} 现在没有现成的选项（可能现状刚变、还没重新生成）。直接写你的决定也行。")
        return None

    if rest == '0':
        o = {'label': '关闭此项', 'actions': [{'type': 'status', 'to': 'done'}]}
        if it['status'] == 'done':
            return say(f"{iid} 已经是关闭状态。")
        try:
            ok, res = execute(core, ag, iid, o, '0')
        except Exception as e:  # noqa: BLE001
            ok, res = False, f'执行出错：{e}'
        if not ok:
            return say('✗ ' + str(res))
        _clear_pending(ag, iid)
        it = core.find(core.load(), iid)
        lc = latest_card(ag, iid)
        note = ''
        if lc:
            err = patch_card(lc[1], handled_card(it, '关闭此项', res))
            if err:
                note = f'（卡片更新失败：{err}）'
            else:
                with _db(ag) as c:
                    c.execute('UPDATE lark_cards SET state="handled" WHERE message_id=?', (lc[1],))
        return say(f'✓ {iid} 已关闭{note}。要恢复：终端里选中它按 t。')

    if re.fullmatch(r'[1-3]', rest):
        k = int(rest)
        p = _open_pending(ag, iid)
        if p and len(p['options']) > 1:          # 刚才那条「两种理解」里选一个
            if k > len(p['options']):
                return say(f"只有 {len(p['options'])} 种理解。")
            return _run(core, ag, iid, p['options'][k - 1], p['origin'], say, pend=p)
        lc = latest_card(ag, iid)
        cur = ag.cache_get(iid, ag.basis(it))
        gen = gen_by_id(ag, lc[0]) if lc else cur          # 没推过卡片就用当前现状的选项（和终端里看到的一致）
        if not gen or not gen.get('options'):
            return say(f"{iid} 现在没有现成的选项。直接写你的决定也行。")
        if k > len(gen['options']):
            return say(f"{iid} 的卡片只有 {len(gen['options'])} 个选项。")
        stale = bool(lc and not (cur and cur.get('gid') == lc[0]))
        return _run(core, ag, iid, gen['options'][k - 1], None, say, stale=stale)

    say('收到，处理中…')
    others, rid = ag.others_text(db['items'], it, core.reply_target, rest)
    res, err = ag.interpret(it, rest, bool(tgt), label, core.now().strftime('%Y-%m-%d %H:%M（%a）'), core.parse_until,
                            others=others, reply_items=rid)
    if not res:
        return say(f'没能落成动作：{err}\n换个说法再发一次，或回到终端里处理。')
    opts = res['options'][:2]
    if len(opts) == 1:
        return _run(core, ag, iid, opts[0], rest, say)
    _set_pending(ag, iid, '', opts, rest)
    rows = ['有两种理解，回「1」或「2」执行其中一个（不回就不执行）：']
    for k, o in enumerate(opts, 1):
        rows.append(f"{k}. {o['label']}")
        for a in o['actions']:
            rows.append('   · ' + ag.describe(a, label) + (a['text'][:300] if a['type'] == 'reply' else post_md(a, 1500, md=False) if a['type'] == 'post' else ''))
    return say('\n'.join(rows))


def _run(core, ag, iid, o, origin, say, pend=None, manual=False, stale=False):
    """直接执行一个选项，回一行结果，并把事项卡改成「已处理」。"""
    if pend:
        _close_pending(ag, pend['id'], 'running')
    try:
        ok, res = execute(core, ag, iid, o, origin, manual=manual)
    except Exception as e:  # noqa: BLE001
        ok, res = False, f'执行出错：{e}'
    if not ok and str(res).startswith('EXTERNAL'):
        # 外部群：Lark 不允许程序代发。把草稿给我，自己发出后回「已发」再执行其余动作
        if pend:
            _close_pending(ag, pend['id'], 'superseded')
        _set_pending(ag, iid, '', [o], origin)
        say(f"没发出（网页版也失败了：{str(res)[9:120]}），其余动作也还没做。复制下面的草稿自己发出后，在本话题回「已发」。")
        return say('\n\n'.join(a['text'] for a in o['actions'] if a['type'] == 'reply'))
    if not ok:
        # 没执行成、且确定一条都没发出去（最多一条回复，失败就是它没发出）：这份待选留着，回同一个数字 /「已发」可以重试。
        # 多条回复的可能前面几条已经发出，重试会重发，不留。
        retry = (sum(a['type'] == 'reply' for a in o['actions']) <= 1 or manual) and not str(res).startswith('执行出错')
        if pend:
            if retry:
                with _db(ag) as c:
                    c.execute('UPDATE lark_pending SET state="open", created_at=? WHERE id=?', (time.time(), pend['id']))
            else:
                _close_pending(ag, pend['id'], 'failed')
        return say('✗ ' + str(res))
    if pend:
        _close_pending(ag, pend['id'], 'done')
    _clear_pending(ag, iid)           # 执行成了：之前没选的「两种理解」/草稿作废，免得之后回「1」执行到旧的
    tail = []
    if '已派 agent' in res:
        tail.append('回「停止」可随时中止')
    if stale:
        tail.append('注意：卡片推出后这一项又有新动静')
    it = core.find(core.load(), iid)
    lc = latest_card(ag, iid)
    if lc and it:
        err = patch_card(lc[1], handled_card(it, o['label'], res))
        if err:
            tail.append(f'卡片没更新：{err}')
        else:
            with _db(ag) as c:
                c.execute('UPDATE lark_cards SET state="handled" WHERE message_id=?', (lc[1],))
    return say('✓ ' + res + ('（' + '；'.join(tail) + '）' if tail else ''))


# ---------------- 停止 ----------------
STOP_WORD = re.compile(r'^\s*(停止|停|stop|中止|终止)\s*$', re.I)
STOP_MSG = re.compile(r'^\s*(?:d\d+\s*[:：,，]?\s*)?(停止|停|stop|中止|终止)\s*$', re.I)


def stop_report(core, ag, iid=None):
    """立刻停掉正在跑的执行（iid=只停这一项），返回每次执行做过的步骤和影响范围。"""
    rows = [r for r in ag.runs_list(active_only=True)
            if r['status'] in ('queued', 'running') and (not iid or r['item_id'] == iid)]
    if not rows:
        return f'{iid} 没有正在执行的任务。' if iid else '没有正在执行的任务。'
    out = []
    for r in rows:
        st = ag.stop_run(r, now_ts=core.ts())
        if st is False:
            out.append(f"{r['item_id']} run {r['id']} 刚好已经结束，没有停（结果看报告）。")
            continue
        imp = ag.run_impact(r)
        ext = [f'发出消息 → {x}' for x in imp['sent']] + imp['external']
        head = '■ 已停止' if st is True else '⚠ 已标记停止，但没能确认进程已退出（请在终端用 ps 查 exec-run ' + str(r['id']) + '）'
        lines = [f"{head} {r['item_id']} run {r['id']}：{r['instruction'][:60]}",
                 f"做了 {imp['steps']} 步" + ('，最后几步：' if imp['last'] else '（还没开始调用工具）')]
        lines += ['  - ' + x for x in imp['last']]
        lines.append('对外影响：' + ('无' if not ext else ''))
        lines += ['  - ' + x for x in ext[:10]] + ([f'  - ……还有 {len(ext) - 10} 项'] if len(ext) > 10 else [])
        lines.append('本地改动：' + ('无' if not imp['local'] else ''))
        lines += ['  - ' + x for x in imp['local'][:6]] + ([f"  - ……还有 {len(imp['local']) - 6} 项"] if len(imp['local']) > 6 else [])
        out.append('\n'.join(lines))
        note = (f"已停止 run {r['id']}（Lark「停止」）：做了 {imp['steps']} 步；对外影响 {len(ext)} 项"
                + (('：' + '；'.join(ext[:5])[:300]) if ext else '') + f"；本地改动 {len(imp['local'])} 项")
        try:
            with core.locked(timeout=600):
                db = core.load()
                x = next((z for z in db['items'] if z['id'] == r['item_id']), None)
                if x is not None:
                    x.setdefault('history', []).append({'at': core.ts(), 'by': 'kan', 'note': note})
                    if x['status'] in ('waiting', 'snoozed'):
                        x['status'] = 'todo'
                        x.pop('snooze_until', None)
                    x['unread'] = True
                    core.save(db)
        except Exception as e:  # noqa: BLE001 - 进程已经停了，记历史失败不能让回报丢掉
            out.append(f"（{r['item_id']} 的处理记录没写进去：{e}）")
    return '\n\n'.join(out) + '\n\n（影响按执行日志里的命令识别；要看全部步骤，在终端打开该事项的报告/日志。）'


OPTIONS_POLL_S = 120        # 多久看一次有没有事项在等出选项
OPTIONS_RETRY_S = 900       # 同一事项出选项失败后，隔这么久再试


def fill_missing_options(core, ag, failed, now=None):
    """给「轮到我」里还没有能选的选项的事项补出选项（界面先把它们放在「执行中」等，12-10）。
    `failed` 是 {事项编号: 上次失败时间}，失败的 OPTIONS_RETRY_S 内不重试，免得反复花钱。返回补出的个数。"""
    now = time.time() if now is None else now
    skip = {i for i, t in failed.items() if now - t < OPTIONS_RETRY_S}
    ok, n, errs = ag.pregenerate(core, limit=4, only_missing=True, exclude=skip)
    for e in errs:
        failed[str(e).split(':', 1)[0]] = now
    return ok


def auto_continue_tick(core, ag):
    """核对挂着「补好后自动继续」的事项：前提满足了就执行当初选的动作；等太久放回「轮到我」。
    返回 [(事项编号, ok, 说明)]，只含这一轮执行或放回的。"""
    done, due = [], []
    with core.locked(timeout=600):
        db = core.load()
        changed = False
        for x in db['items']:
            ac = x.get('auto_continue')
            if not ac:
                continue
            if x['status'] == 'done':
                x.pop('auto_continue', None)
                changed = True
                continue
            miss = ag.precheck_missing(ac.get('precheck'))
            if not miss:
                due.append((x['id'], ac))
                x.pop('auto_continue', None)      # 先摘掉，免得下一轮重复执行
                changed = True
            elif _age_s(core, ac.get('since')) > AUTO_CONTINUE_MAX_S:
                x.pop('auto_continue', None)
                x['status'], x['unread'] = 'todo', True
                x.setdefault('history', []).append({'at': core.ts(), 'by': 'bot', 'note':
                    f"「{ac.get('label')}」等了 3 天前提还没满足（{'；'.join(miss)}），放回轮到我"})
                done.append((x['id'], False, '等了 3 天前提还没满足，放回轮到我'))
                changed = True
        if changed:
            core.save(db)
    for iid, ac in due:
        ok, res = execute(core, ag, iid, {'label': ac['label'], 'actions': ac['actions']},
                          origin='前提已满足，自动继续', surface='自动继续')
        done.append((iid, ok, res))
    return done


def options_watch():
    failed = {}
    while True:
        time.sleep(OPTIONS_POLL_S)
        try:
            core = load_core()
            ag = core.load_agent()
            for iid, ok, res in auto_continue_tick(core, ag):
                print(f"{time.strftime('%F %T')} {iid} 自动继续{'' if ok else '没成功'}：{str(res)[:160]}", flush=True)
            ok = fill_missing_options(core, ag, failed)
            if ok:
                print(f"{time.strftime('%F %T')} 补出选项 {ok} 项", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"{time.strftime('%F %T')} 补出选项出错：{e!r}", flush=True)


def listen():
    try:
        import lark_oapi as lark
    except ImportError:
        raise NotConfigured('dbox lark listen 需要 lark-oapi：pip install "dbox[lark]"（或 pip install lark-oapi）') from None
    me = _me_open_id()
    secret = _secret()
    from lark_oapi.api.im.v1 import P2ImMessageReceiveV1
    q = queue.Queue()

    def run_one(mid, text, root):
        try:
            handle(load_core(), load_agent_mod(), mid, text, root)
        except Exception as e:  # noqa: BLE001
            print(f"{time.strftime('%F %T')} 处理 {mid} 出错：{e!r}", flush=True)
            try:
                reply_text(mid, f'处理出错：{e}')
            except Exception:  # noqa: BLE001
                pass

    def worker():
        while True:
            run_one(*q.get())

    threading.Thread(target=worker, daemon=True).start()

    def resume_watch():
        # 被打断的执行（超时/被杀/机器休眠醒来）5 分钟内自动续跑一次（12-09）
        while True:
            time.sleep(300)
            try:
                started = load_core().resume_interrupted()
                if started:
                    print(f"{time.strftime('%F %T')} 自动续跑：{started}", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"{time.strftime('%F %T')} 自动续跑检查出错：{e!r}", flush=True)

    threading.Thread(target=resume_watch, daemon=True).start()
    threading.Thread(target=options_watch, daemon=True).start()

    def on_msg(data: P2ImMessageReceiveV1):
        ev = data.event
        m, sender = ev.message, ev.sender
        who = sender.sender_id.open_id if sender and sender.sender_id else None
        if who != me or m.chat_type != 'p2p':
            print(f"{time.strftime('%F %T')} 忽略非 {S.me_name} 私聊的消息（{who} / {m.chat_type}）", flush=True)
            return
        if m.create_time and time.time() - int(m.create_time) / 1000 > MSG_MAX_AGE_S:
            return
        with _db(load_agent_mod()) as c:
            if c.execute('SELECT 1 FROM lark_msgs WHERE message_id=?', (m.message_id,)).fetchone():
                return
            c.execute('INSERT INTO lark_msgs VALUES (?,?)', (m.message_id, time.time()))
        if m.message_type != 'text':
            return          # 文件、图片等非文字消息不当指令处理
        try:
            text = json.loads(m.content).get('text', '')
        except ValueError:
            text = ''
        print(f"{time.strftime('%F %T')} 收到：{text[:80]}", flush=True)
        if STOP_MSG.match(text):      # 停止不排队：前面可能正有一条执行占着处理线程
            threading.Thread(target=run_one, args=(m.message_id, text, m.root_id or None), daemon=True).start()
            return
        q.put((m.message_id, text, m.root_id or None))

    handler = lark.EventDispatcherHandler.builder('', '').register_p2_im_message_receive_v1(on_msg).build()
    lark.ws.Client(S.app_id, secret, event_handler=handler, domain=lark.LARK_DOMAIN, log_level=lark.LogLevel.INFO).start()


def status(core=None):
    core = core or load_core()
    ag = core.load_agent()
    with _db(ag) as c:
        for r in c.execute('SELECT item_id, gid, sent_at, state FROM lark_cards ORDER BY sent_at DESC LIMIT 15'):
            print('卡片', *r)
        for r in c.execute('SELECT id, item_id, state, origin FROM lark_pending ORDER BY id DESC LIMIT 5'):
            print('待选', *r)


def main(argv, core=None):
    """返回退出码；缺配置时打印原因并返回 2，不发任何东西。"""
    cmd = argv[0] if argv else 'status'
    try:
        if cmd == 'push':
            only = [a.upper() for a in argv[1:] if re.fullmatch(r'[dD]\d+', a)]
            now = '--now' in argv or '-f' in argv
            push(core, only=only or None, force=now, limit=10 if now else PUSH_MAX, dry='--dry-run' in argv)
        elif cmd == 'refresh':
            core = core or load_core()
            print(refresh_and_push(core, core.load_agent()))
        elif cmd == 'listen':
            listen()
        elif cmd == 'status':
            status(core)
        else:
            print(__doc__)
    except NotConfigured as e:
        print(str(e), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
