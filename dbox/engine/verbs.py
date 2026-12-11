"""界面 → 引擎的动作入口（`dbox engine <verb>`，协议见 dbox/engine/__init__.py）。

界面只管显示；回复、改状态、派 agent、出选项、把你写的话落成动作，都走引擎
（core / agent / larkd）——和 Lark 机器人、定时 autocron 是同一份代码、同一份数据。

    dbox engine <verb>    stdin: JSON    stdout: 最后一行 JSON {"ok", "message", ...}
"""
import json
import os
import subprocess
import sys

from .conf import S, ensure

SURFACE = '终端新版'


def _detach(argv):
    st = ensure()
    os.makedirs(st.box, exist_ok=True)
    log = open(os.path.join(st.box, 'engine-refresh.log'), 'a')
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                     start_new_session=True, cwd=st.box, env=st.env())


def _today(core):
    return core.now().strftime('%Y-%m-%d %H:%M（%a）')


def _item(core, iid):
    db = core.load()
    it = core.find(db, iid)
    if not it:
        raise LookupError(f'找不到 {iid}')
    return db, it


def _ctx(core, ag, db, it, query=''):
    tgt = core.reply_target(it)
    others, rid = ag.others_text(db['items'], it, core.reply_target, query)
    return bool(tgt), (tgt or {}).get('label', ''), {'others': others, 'reply_items': rid}


_WEEK = {'一': 0, '二': 1, '三': 2, '四': 3, '五': 4, '六': 5, '日': 6, '天': 6}


def normalize_until(core, text):
    """把「明天 10:00 / 后天 / 周五 / 下周一 14:00 / 15:30 / 12-05 10:00」换成引擎认的
    2026-12-05 10:00；引擎原生写法（2h / 3d / 11-25 / 2026-11-25）原样放行。认不出返回 None。"""
    import re
    from datetime import timedelta
    s = re.sub(r'\s+', ' ', (text or '').strip())
    if core.parse_until(s, strict=False):
        return s
    now = core.now()
    m = re.fullmatch(r'(.*?)\s*(\d{1,2})[:：点](\d{2})?分?', s)
    day, hm = (m.group(1).strip(), (int(m.group(2)), int(m.group(3) or 0))) if m else (s, None)
    if re.fullmatch(r'\d{1,2}-\d{1,2}', day):
        mo, d = map(int, day.split('-'))
        date = now.replace(month=mo, day=d)
    elif day in ('', '今天', '今晚'):
        date = now
    elif day in ('明天', '明早', '明晚'):
        date = now + timedelta(days=1)
    elif day == '后天':
        date = now + timedelta(days=2)
    else:
        w = re.fullmatch(r'(下)?(?:周|星期|礼拜)([一二三四五六日天])', day)
        if not w:
            return None
        ahead = (_WEEK[w.group(2)] - now.weekday()) % 7 or 7
        if w.group(1) and ahead < 7:
            ahead += 7 if _WEEK[w.group(2)] >= now.weekday() else 0
        date = now + timedelta(days=ahead)
    hh, mm = hm or ((20, 0) if day.endswith('晚') else (9, 0))
    if not (0 <= hh < 24 and 0 <= mm < 60):
        return None
    out = date.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if out <= now:
        if day not in ('', '今天', '今晚'):
            return None
        out += timedelta(days=1)            # 只写了「15:30」且已过 → 明天这个点
    return out.strftime('%Y-%m-%d %H:%M')


def execute(lk, core, ag, p):
    o = p.get('option') or {}
    label = o.get('label') or o.get('detail') or o.get('title') or '执行'
    acts = [a for a in (o.get('actions') or []) if isinstance(a, dict) and a.get('type')]
    if not acts:
        return {'ok': False, 'message': '这个选项没有可执行的动作'}
    for a in acts:
        if a['type'] == 'snooze':
            until = normalize_until(core, a.get('text'))
            if not until:
                return {'ok': False, 'message': f"没认出「{a.get('text')}」，没有暂缓。可以写 3d / 2h / 明天 10:00 / 周五 / 12-05 / 2026-12-05 10:00"}
            a['text'] = until
    chosen = {'label': label, 'actions': acts}
    chosen.update({k: o[k] for k in ('precheck', 'auto_continue') if o.get(k)})
    ok, msg = lk.execute(core, ag, p['item_id'], chosen,
                         origin=p.get('origin'), surface=SURFACE)
    if not ok and str(msg).startswith('EXTERNAL:'):
        return {'ok': False, 'message': '机器人发不进这个群、网页版也没发出（' + msg[9:120]
                + '）。请你自己在 Lark 里发出后，在 Lark 卡片话题里回「已发」'}
    if ok and any(a['type'] == 'reply' for a in acts):
        # lk.execute 在守护线程里补刷新；本进程马上退出会把它带走，这里换成独立进程
        _detach(S.dbox_argv('refresh', p['item_id']))
    return {'ok': bool(ok), 'message': msg}


def suggest(lk, core, ag, p):
    db, it = _item(core, p['item_id'])
    can, label, kw = _ctx(core, ag, db, it)
    b = ag.basis(it)
    res, err = ag.suggest(it, can, label, _today(core), core.parse_until, **kw)
    if not res:
        return {'ok': False, 'message': err or 'agent 没给出选项'}
    ag.cache_put(it['id'], b, res, 'suggest', None, now_ts=core.ts())
    ag.apply_digest(core, it['id'], res, b)
    return {'ok': True, 'message': f"有 {len(res.get('options') or [])} 个新选项，回车查看"}


def interpret(lk, core, ag, p):
    db, it = _item(core, p['item_id'])
    text = (p.get('text') or '').strip()
    can, label, kw = _ctx(core, ag, db, it, text)
    res, err = ag.interpret(it, text, can, label, _today(core), core.parse_until, **kw)
    if not res:
        return {'ok': False, 'message': err or '没能落成动作'}
    # 存成旧版同款「待确认」（generations kind=interpret, consumed=0）：退出界面不丢，旧版/Lark 也看得到；
    # 新版执行或丢掉时会把它标 consumed
    gid = ag.cache_put(it['id'], ag.basis(it), res, 'interpret', text, now_ts=core.ts())
    return {'ok': True, 'message': '已落成动作', 'options': res.get('options') or [], 'gid': gid}


def refresh(lk, core, ag, p):
    """u：同步跑一次完整刷新（拉新消息 → agent 分拣到事项 → 对方回了就挪回轮到我），
    跑完对比前后状态，告诉界面哪些「等对方」回到了「轮到我」、有没有新事项。"""
    before = {i['id']: i['status'] for i in core.load()['items']}
    argv = S.dbox_argv('refresh')
    if p.get('item_id'):
        argv.append(p['item_id'])
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=int(p.get('timeout') or 420),
                             cwd=S.box, env=S.env())
    except subprocess.TimeoutExpired:
        return {'ok': False, 'message': '刷新超过 7 分钟没跑完，已放弃；稍后再按 u'}
    # 和定时任务（dbox cron）一样：刷新完再给有新动静、缺选项的事项预先出选项
    pre = ''
    if out.returncode == 0 and not p.get('item_id'):
        try:
            ok_n, n, _errs = ag.pregenerate(core)
            pre = f'；预先出好 {ok_n} 件的选项' if n else ''
        except Exception as e:  # noqa: BLE001 - 出选项失败不影响刷新结果
            pre = f'；预出选项失败：{str(e)[:60]}'
    after = core.load()['items']
    back = [i['id'] for i in after if before.get(i['id']) == 'waiting' and i['status'] == 'todo']
    woke = [i['id'] for i in after if before.get(i['id']) == 'snoozed' and i['status'] == 'todo']
    new = [i['id'] for i in after if i['id'] not in before]
    if out.returncode != 0:
        tail = (out.stderr or out.stdout or '').strip().splitlines()[-1:] or ['未知错误']
        return {'ok': False, 'message': f'刷新失败：{tail[0][:150]}'}
    parts = [f"{len(back)} 件等对方的回到轮到我（{' '.join(back)}）" if back else '等对方里没有对方新回复的']
    if woke:
        parts.append(f"暂缓到期 {' '.join(woke)}")
    if new:
        parts.append(f"新事项 {' '.join(new)}")
    warns = [ln for ln in (out.stdout or '').splitlines() if ln.startswith('⚠')]   # 如认不出我在 Lark 上的身份
    return {'ok': True, 'message': ''.join(w + '\n' for w in warns) + '刷新完成：' + '；'.join(parts) + pre,
            'back': back, 'new': new}


def add(lk, core, ag, p):
    title = (p.get('title') or '').strip()
    if not title:
        return {'ok': False, 'message': '标题是空的'}
    with core.locked(timeout=60):
        db = core.load()
        core.cmd_add(db, [title])
        core.save(db)
        new_id = db['items'][-1]['id']
    return {'ok': True, 'message': f'已新建 {new_id}「{title[:30]}」'}


def _hosted_paths(core):
    st = ensure()
    return st.bot_pause_file, st.hosted_since_file


_LEVEL_NAME = {'safe': '托管 b', 'full': '全权托管 B'}
_LEVEL_DESC = {
    'safe': '只记笔记、改下一步/截止/状态、暂缓、派只读核实，不替你回复或发消息',
    'full': '在 b 之上，对「轮到我」且已出好选项的事项，判断你会毫不犹豫选哪个就直接执行（回复、派 agent 都算）；'
            '催人、做承诺、外部群、删生产/改权限/合别人的 PR、拿不准的一律留给你。每轮做了事会在 Lark 推小结，回「托管」随时查',
}


def hosted_mode(lk, core, ag, p):
    """托管模式开关：{} 查询；{"on": true, "level": "safe"|"full"} 打开或换档（删暂停文件、马上跑一轮）；
    {"on": false} 关闭（恢复暂停文件），并汇总托管期间 agent 做了什么。回复带 level。"""
    pause, since_file = _hosted_paths(core)
    level = core.hosted_level()
    since = open(since_file).read().strip() if os.path.exists(since_file) else ''
    want = p.get('on')
    if want is None:
        return {'ok': True, 'on': bool(level), 'level': level, 'since': since, 'message': ''}
    if want:
        new = 'full' if p.get('level') == 'full' else 'safe'
        if level == new:
            return {'ok': True, 'on': True, 'level': new, 'since': since, 'message': f'{_LEVEL_NAME[new]}本来就开着'}
        os.makedirs(S.box, exist_ok=True)
        open(S.hosted_level_file, 'w').write(new)
        if not level:
            if os.path.exists(pause):
                os.remove(pause)
            since = core.ts()
            open(since_file, 'w').write(since)
        _detach(S.dbox_argv('autocron'))
        head = f'已从{_LEVEL_NAME[level]}换到{_LEVEL_NAME[new]}' if level else f'{_LEVEL_NAME[new]}已打开'
        return {'ok': True, 'on': True, 'level': new, 'since': since,
                'message': f'{head}：agent 现在先跑一轮，之后每小时一轮（夜里也跑）；{_LEVEL_DESC[new]}'}
    if not level:
        return {'ok': True, 'on': False, 'level': '', 'since': '', 'message': '本来就没在托管'}
    # 关闭：恢复暂停文件，汇总这段时间做过的事
    open(pause, 'w').write(f'{S.me_name} 关闭托管 {core.ts()}\n')
    if os.path.exists(since_file):
        os.remove(since_file)
    head, lines, _n = core.hosted_digest(since or '9999')
    return {'ok': True, 'on': False, 'level': '', 'since': '',
            'message': f'{_LEVEL_NAME[level]}已关闭：{head}',
            'summary': [f"{_LEVEL_NAME[level]} {since or '?'} → {core.ts()}：{head}"] + lines}


VERBS = {'autopilot': hosted_mode, 'execute': execute, 'suggest': suggest, 'interpret': interpret, 'refresh': refresh, 'add': add}


def main(argv=None, stdin=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    verb = argv[0] if argv else ''
    if verb not in VERBS:
        print(json.dumps({'ok': False, 'message': f'不认识的动作：{verb}'}, ensure_ascii=False))
        return 2
    try:
        ensure()
        p = json.loads((stdin if stdin is not None else sys.stdin).read() or '{}')
        from . import larkd as lk
        core, ag = lk.load_core(), lk.load_agent_mod()
        out = VERBS[verb](lk, core, ag, p)
    except Exception as e:  # noqa: BLE001 - 任何异常都要以 JSON 回给界面，不能让它干等
        out = {'ok': False, 'message': f'{type(e).__name__}: {e}'[:300]}
    except SystemExit as e:  # 引擎在「找不到事项」等情况下直接 sys.exit，信息已印在 stderr/stdout
        out = {'ok': False, 'message': f'引擎中止（{e.code}）'}
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get('ok') else 1


if __name__ == '__main__':
    sys.exit(main())
