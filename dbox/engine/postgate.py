"""Hold everything an agent run would post until I have read it ("send.review").

A run's agent posts by running a shell command: lark-cli / the web plugin for
chat messages, gh for pull requests and issues, curl for ticket comments,
field edits and transitions. The run's Bash hook (sendguard `hook pre`) passes
every command through `gate()`:

  - a command that posts is not run. The whole command is stored, with copies of
    the files it reads, so what I read is exactly what goes out later. The agent
    is told it is waiting for my review and carries on with the rest.
  - a script that posts from inside (python / node / a shell script) is refused:
    its text can't be shown before it runs, so the agent has to post with one
    plain command instead.
  - a new topic in a chat listed in `send.no_new_topics` is refused outright.

Held posts become options on the item ("send after review"); picking one calls
`release()`, which runs the stored command as is. Nothing here runs outside an
agent run, and my own replies chosen from options are not touched.
"""
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time

from . import sendguard
from .conf import S, ensure

BASE_VERB = {'create': '新建记录', 'update': '改记录', 'upsert': '改记录', 'delete': '删记录', 'remove': '删记录',
             'batch-create': '批量新建记录', 'batch-update': '批量改记录', 'batch-delete': '批量删记录'}
STATE_LABEL = {'sent': '已发出', 'failed': '发送失败', 'dropped': '已放弃'}
KIND_LABEL = {'lark': 'Lark 消息', 'web': 'Lark 消息（网页版）', 'github': 'GitHub', 'jira': 'Jira', 'api': '外部接口'}
WRITE_METHODS = {'POST', 'PUT', 'PATCH', 'DELETE'}
GH_WRITES = {('pr', 'create'), ('pr', 'edit'), ('pr', 'comment'), ('pr', 'review'), ('pr', 'close'), ('pr', 'reopen'),
             ('pr', 'ready'), ('issue', 'create'), ('issue', 'edit'), ('issue', 'comment'), ('issue', 'close'),
             ('issue', 'reopen'), ('release', 'create')}
LARK_IM_WRITES = {'forward', 'merge_forward', 'urgent_app', 'urgent_sms', 'urgent_phone'}
API_HOSTS = (('atlassian.net', 'jira'), ('api.github.com', 'github'), ('open.larksuite.com', 'lark'),
             ('open.feishu.cn', 'lark'))
INTERPRETERS = re.compile(r'^(python[0-9.]*|node|ruby|perl|bash|sh|zsh|osascript|deno|bun)$')
SCRIPT_POSTS = [
    re.compile(r'atlassian\.net', re.I),
    re.compile(r'/comment\b|/transitions\b|/worklog\b|/remotelink\b', re.I),
    re.compile(r'''\.(post|put|delete)\(|["'](POST|PUT|DELETE)["']|-X\s*(POST|PUT)|method\s*=''', re.I),
]
SCRIPT_POSTS_ANY = re.compile(
    r'''\bgh["',\s]+(pr|issue)["',\s]+(create|edit|comment|review|close)\b'''
    r'|\+messages-(send|reply)\b|im/v1/messages'
    r'|api\.github\.com[^\n]*/(comments|reviews)\b', re.I)
# a post sent in a loop, or from a file whose name is built from a variable, can't be shown before it runs
LOOP = re.compile(r'(^|[;&|\n]\s*|\bdo\s+)(for|while|until)\s')
VAR_FILE = re.compile(r'(@|--body-file\s+|--input\s+)["\']?[^\s"\']*\$(?!\()')
DATA_FILE_MAX = 2 * 1024 * 1024
SYSTEM_DIRS = ('/usr/', '/bin/', '/sbin/', '/opt/', '/System/', '/Library/', '/Applications/', '/private/var/db/')


def _conn():
    ensure()
    c = sqlite3.connect(S.agent_db, timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS held_posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, item TEXT, run TEXT, kind TEXT, target TEXT,
        target_name TEXT, text TEXT, command TEXT NOT NULL, cwd TEXT, state TEXT NOT NULL, result TEXT, done_at REAL)""")
    c.execute('CREATE INDEX IF NOT EXISTS held_posts_item ON held_posts(item, state)')
    return c


def held_dir():
    return os.path.join(ensure().box, 'held')


# ---------- reading a command ----------

HEREDOC = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_][\w-]*)\2")


def strip_heredocs(command):
    """Drop heredoc bodies: `cat > f <<'EOF' … EOF` writes data, it does not run what is in it.
    (A heredoc fed to an interpreter is still caught by the script check, which reads the raw command.)"""
    out, pos = [], 0
    for m in HEREDOC.finditer(command):
        if m.start() < pos:
            continue
        nl = command.find('\n', m.end())
        if nl < 0:
            break
        end = re.compile(r'^' + ('[ \t]*' if m.group(1) else '') + re.escape(m.group(3)) + r'[ \t]*$', re.M).search(command, nl + 1)
        out.append(command[pos:nl + 1])
        pos = end.end() if end else len(command)
    out.append(command[pos:])
    return ''.join(out)


def heredoc_bodies(command):
    """[(file it is written to or '', body)] for every heredoc in the command."""
    out = []
    for m in HEREDOC.finditer(command):
        nl = command.find('\n', m.end())
        if nl < 0:
            break
        end = re.compile(r'^' + ('[ \t]*' if m.group(1) else '') + re.escape(m.group(3)) + r'[ \t]*$', re.M).search(command, nl + 1)
        body = command[nl + 1:end.start() if end else len(command)].rstrip('\n')
        line = command[command.rfind('\n', 0, m.start()) + 1:m.start()]
        dest = re.search(r'>>?\s*(\S+)\s*$', line) or re.search(r'>>?\s*(\S+)', command[m.end():nl])
        out.append((dest.group(1).strip('\'"') if dest else '', body))
    return out


def _segments(command):
    try:
        lx = shlex.shlex(command, posix=True, punctuation_chars=';&|')
        lx.whitespace_split = True
        toks = list(lx)
    except ValueError:
        toks = command.split()
    seg, out = [], []
    for t in toks:
        if t and set(t) <= set(';&|'):
            if seg:
                out.append(seg)
            seg = []
        else:
            seg.append(t)
    if seg:
        out.append(seg)
    return out


def _seg_cwds(command, cwd):
    """[(segment, cwd)] following `cd DIR`, so a relative path after it resolves where the shell would look."""
    cur = cwd or os.getcwd()
    out = []
    for seg in _segments(command):
        out.append((seg, cur))
        if seg and seg[0] == 'cd' and len(seg) >= 2 and '$' not in seg[1] and '`' not in seg[1]:
            d = os.path.expanduser(seg[1])
            cur = d if os.path.isabs(d) else os.path.normpath(os.path.join(cur, d))
    return out


def _outputs(command, cwd):
    """Files the command itself writes (`> f`, `>> f`, `-o f`): made fresh when it runs, so never shown or copied."""
    outs = set()
    for seg, c in _seg_cwds(command, cwd):
        for j, t in enumerate(seg):
            name = None
            if t in ('>', '>>', '1>', '1>>', '-o', '--output') and j + 1 < len(seg):
                name = seg[j + 1]
            elif re.match(r'^\d?>>?[^>&]', t):
                name = re.sub(r'^\d?>>?', '', t)
            if name:
                p_ = os.path.expanduser(name)
                outs.add(os.path.normpath(p_ if os.path.isabs(p_) else os.path.join(c, p_)))
    return outs


def _inputs(command, cwd):
    """Existing data files the command reads (not the ones it writes), in order of appearance."""
    command = strip_heredocs(command)
    outs, found = _outputs(command, cwd), []
    for seg, c in _seg_cwds(command, cwd):
        for t in seg[1:]:
            for cand in _raw_paths(t):
                f = _file_arg(cand, c)
                if f and not os.access(f, os.X_OK) and os.path.normpath(f) not in outs and f not in found:
                    found.append(f)
    return found


def _fill_bodies(posts, command, cwd):
    """A post whose text the command doesn't carry directly (e.g. a JSON body built by jq from a text file in the
    same command) shows the files the command reads. Returns the posts whose text still can't be read."""
    missing = [p for p in posts if not p.get('text') or p.get('raw_args')]
    if not missing:
        return []
    plain = strip_heredocs(command)
    parts = [(os.path.basename(dest) or 'heredoc', body) for dest, body in heredoc_bodies(command)]
    parts += [(os.path.basename(f), _read(f) or '') for f in _inputs(plain, cwd)]
    parts = [(n, b.strip()) for n, b in parts if b.strip()]
    blob = '\n\n'.join((f'〔{n}〕\n' if len(parts) > 1 else '') + b for n, b in parts).strip()
    readable = '\n\n'.join((f'〔{n}〕\n' if len(parts) > 1 else '') + (_json_body(b) or b) for n, b in parts).strip()
    for p in missing:
        if not blob:
            continue
        if p.get('raw_args'):
            p['text'] = readable + '\n\n参数：' + (p.get('text') or '')
        else:
            p['text'] = _adf_text(blob) if p.get('kind') == 'jira' else readable
        p.pop('raw_args', None)
    return [p for p in missing if not p.get('text') and p.get('needs_body')]


def _opts(toks):
    """--flag value / --flag=value / -f value → {flag: [values]}; positional words under ''."""
    out, j = {}, 0
    while j < len(toks):
        k = toks[j]
        if k.startswith('-') and len(k) > 1:
            if k.startswith('--') and '=' in k:
                a, b = k.split('=', 1)
                out.setdefault(a, []).append(b)
            elif j + 1 < len(toks) and not toks[j + 1].startswith('-'):
                out.setdefault(k, []).append(toks[j + 1])
                j += 1
            else:
                out.setdefault(k, []).append(True)
        else:
            out.setdefault('', []).append(k)
        j += 1
    return out


def _first(o, *keys):
    for k in keys:
        for v in o.get(k) or []:
            if isinstance(v, str):
                return v
    return None


def _file_arg(v, cwd):
    """'@path' / 'field=@path' / '$(cat path)' / plain path → existing data file path, else None."""
    if not isinstance(v, str):
        return None
    m = re.match(r'^\$\(\s*cat\s+([^\s)]+)\s*\)$', v.strip())
    cand = m.group(1) if m else v.split('=@', 1)[1] if '=@' in v else v[1:] if v.startswith('@') else v
    if not cand or cand.startswith('-'):
        return None
    path = os.path.expanduser(cand)
    if not os.path.isabs(path):
        path = os.path.join(cwd or os.getcwd(), path)
    try:
        if os.path.isfile(path) and os.path.getsize(path) <= DATA_FILE_MAX and not path.startswith(SYSTEM_DIRS):
            return path
    except OSError:
        pass
    return None


def _read(path):
    try:
        return open(path, encoding='utf-8', errors='replace').read()
    except OSError:
        return None


def _value_text(v, cwd):
    if v is None or v is True:
        return None
    f = _file_arg(v, cwd)
    if f and (v.startswith('@') or '=@' in v or v.startswith('$(')):
        return _read(f)
    if '$(' in v or '`' in v:
        return None
    return v


def _json_body(raw):
    """A JSON payload as I'd read it before it goes out: one line per field, long or multi-line strings as their own
    block with real line breaks (not a one-line blob full of \\n). None when raw isn't a JSON object/array."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, (dict, list)):
        return None
    blocks = []

    def walk(x, path):
        if isinstance(x, dict) and x:
            for k, v in x.items():
                walk(v, f'{path}.{k}' if path else str(k))
        elif isinstance(x, list) and any(isinstance(v, (dict, list)) for v in x):
            for i, v in enumerate(x):
                walk(v, f'{path}[{i}]')
        elif isinstance(x, str) and ('\n' in x or len(x) > 80):
            blocks.append(f'〔{path or "正文"}〕\n{x.strip()}')
        else:
            v = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)
            blocks.append(f'{path}：{v}' if path else v)
    walk(data, '')
    return '\n'.join(blocks) if blocks else None


def _adf_text(raw):
    """Jira bodies are JSON (often ADF): pull the readable strings out; otherwise return the text as is."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    parts = []

    def walk(x, key=''):
        if isinstance(x, dict):
            for k, v in x.items():
                walk(v, k)
        elif isinstance(x, list):
            for v in x:
                walk(v, key)
        elif isinstance(x, str) and key in ('text', 'body', 'title', 'name', 'id', 'value', 'summary', 'event'):
            parts.append(f'{key}={x}' if key in ('id', 'name', 'event', 'value') else x)
    walk(data)
    return '\n'.join(parts) if parts else raw


def _gh(seg, i, cwd, outs=()):
    rest = seg[i + 1:]
    if len(rest) >= 2 and (rest[0], rest[1]) in GH_WRITES:
        o = _opts(rest[2:])
        repo = _first(o, '-R', '--repo') or _git_repo(cwd)
        num = next((p for p in o.get('', []) if re.match(r'^#?\d+$', p) or '/pull/' in p or '/issues/' in p), '')
        body = _value_text(_first(o, '--body', '-b'), cwd)
        bf = _first(o, '--body-file', '-F')
        if body is None and bf:
            f = _file_arg(bf, cwd) if bf != '-' else None
            body = _read(f) if f and os.path.normpath(f) not in outs else None
        title = _first(o, '--title', '-t')
        verdict = next((w for w in ('--approve', '--request-changes', '--comment', '-a', '-r', '-c') if w in o), '')
        reviewers = ', '.join(v for k in ('--reviewer', '--add-reviewer') for v in o.get(k, []) if isinstance(v, str))
        text = '\n'.join(x for x in (f'标题：{title}' if title else '', f'评审结论：{verdict}' if verdict else '',
                                     f'请评审：{reviewers}' if reviewers else '', body or '') if x)
        return {'kind': 'github', 'target': f"{repo or '当前仓库'} {rest[0]} {rest[1]} {num}".strip(), 'text': text or None,
                'needs_body': bool(bf or _first(o, '--body', '-b'))}
    if rest[:1] == ['api']:
        o = _opts(rest[1:])
        method = (_first(o, '-X', '--method') or '').upper()
        endpoint = next(iter(o.get('', [])), '')
        fields = [v for k in ('-f', '-F', '--field', '--raw-field') for v in o.get(k, []) if isinstance(v, str)]
        has_input = bool(o.get('--input'))
        if endpoint == 'graphql':
            write = 'mutation' in ' '.join(seg)
        else:
            write = method in WRITE_METHODS or (not method and (fields or has_input))
        if not write:
            return None
        texts = []
        for fv in fields:
            k, _, v = fv.partition('=')
            texts.append(f'{k}: {_value_text(v, cwd) if v.startswith("@") else v}')
        if has_input:
            texts.append(_read(_file_arg(_first(o, '--input'), cwd) or '') or '')
        return {'kind': 'github', 'target': f'{method or "POST"} {endpoint}', 'text': '\n'.join(t for t in texts if t) or None}
    return None


def _assigns(command):
    """VAR=value / export VAR=value written in the same command (a URL is often built from one)."""
    out = {}
    for m in re.finditer(r'''(?:^|[\s;&|(])(?:export\s+)?([A-Za-z_]\w*)=("[^"]*"|'[^']*'|[^\s;&|)]+)''', command):
        out[m.group(1)] = m.group(2).strip('"\'')
    return out


def _expand(v, env):
    return re.sub(r'\$\{?([A-Za-z_]\w*)\}?', lambda m: env.get(m.group(1), m.group(0)), v)


def _api_host_in(text):
    return next((kind for host, kind in API_HOSTS if host in text), None)


def _url_hit(cands, command):
    """(url, kind) of the first API host URL among cands. A URL still holding an unknown $VAR after
    expansion counts when the command names an API host anywhere (BASE=…atlassian.net is set elsewhere)."""
    env = _assigns(command)
    for u in cands:
        x = _expand(u, env)
        kind = _api_host_in(x) if '://' in x else None
        if kind:
            return x, kind
        if '$' in x and ('/' in x or x.startswith('$')):
            kind = _api_host_in(command)
            if kind:
                return x if '://' in x else 'https://' + x.lstrip('$'), kind
    return None


def _curl(seg, i, cwd, command='', outs=()):
    o = _opts(seg[i + 1:])
    cands = [u for u in o.get('', []) + [v for v in o.get('--url', []) if isinstance(v, str)]
             if '://' in u or u.startswith('$') or u.startswith('"$')]
    hit = _url_hit(cands, command or ' '.join(seg))
    if not hit:
        return None
    url, kind = hit
    method = (_first(o, '-X', '--request') or '').upper()
    datas = [v for k in ('-d', '--data', '--data-raw', '--data-binary', '--data-urlencode', '--json', '-F', '--form', '-T',
                         '--upload-file') for v in o.get(k, []) if isinstance(v, str)]
    if not (method in WRITE_METHODS or (not method and datas)):
        return None
    path = url.split('://', 1)[1]
    if kind == 'jira' and re.search(r'/search\b|/jql\b|/expression/|/bulkfetch', path):
        return None
    if kind == 'lark' and '/auth/' in path:
        return None
    if kind == 'github' and path.rstrip('/').endswith('/graphql') and 'mutation' not in ' '.join(seg):
        return None
    texts = []
    for d in datas:
        f = _file_arg(d, cwd)
        if f and os.path.normpath(f) in outs:
            continue                    # written by this same command: its source files are shown instead
        if d.startswith('@') or '=@' in d:
            t = _read(f) if f else None     # never show the bare path as if it were the text
        else:
            t = _value_text(d, cwd)
            if t is None and f:
                t = _read(f)
        if t:
            texts.append(_adf_text(t) if kind == 'jira' else t)
    key = re.search(r'/issue/([A-Z][A-Z0-9]+-\d+)', path)
    tgt = f"{method or 'POST'} {key.group(1) + ' ' if key else ''}{path.split('?')[0]}"
    return {'kind': kind if kind != 'lark' else 'api', 'target': tgt, 'text': '\n'.join(texts) or None,
            'needs_body': bool(datas) and not re.search(r'/transitions\b', path)}


def _lark_other(seg, i):
    """lark-cli writes that are not +messages-send/+messages-reply (those go through sendguard.parse_sends)."""
    rest = seg[i + 1:]
    if rest[:1] == ['im'] and len(rest) > 2 and rest[1] == 'messages' and rest[2] in LARK_IM_WRITES:
        return {'kind': 'lark', 'target': f'im messages {rest[2]}', 'text': ' '.join(rest[3:]), 'raw_args': True}
    words = set(rest)
    if '+comment' in words or ({'comments', 'comment'} & words and {'create', 'reply', 'patch'} & words):
        return {'kind': 'lark', 'target': ' '.join(rest[:3]), 'text': ' '.join(rest[3:]), 'raw_args': True}
    if rest[:1] == ['api'] and len(rest) > 2 and rest[1].upper() in WRITE_METHODS and '/auth/' not in rest[2]:
        return {'kind': 'api', 'target': f'{rest[1].upper()} {rest[2]}', 'text': ' '.join(rest[3:]), 'raw_args': True}
    if len(rest) > 1 and _lark_outward(rest):
        post = {'kind': 'lark', 'target': ' '.join(rest[:2]), 'text': ' '.join(rest[2:]), 'raw_args': True}
        if rest[0] == 'base':
            o = _opts(rest[2:])
            tbl, rec = _first(o, '--table-id'), _first(o, '--record-id')
            post['name'] = ' '.join(x for x in ('多维表格', tbl and f'表 {tbl}', rec and f'记录 {rec}',
                                                BASE_VERB.get(rest[1].split('-', 1)[-1], rest[1])) if x)
            inline = _first(o, '--json')
            fields = _json_body(inline) if inline and not inline.startswith('@') else None
            if fields:
                post.update(text=fields, raw_args=False)
        return post
    return None


# lark-cli commands other people see: mail that is sent (not just drafted), tasks and invites that notify
# their members, doc comments and shares, shared Base records, new chats / members, read receipts.
LARK_OUTWARD = {
    'mail': {'+draft-send', '+send-receipt', '+share-to-chat'},
    'task': {'+create', '+assign', '+comment', '+followers', '+update', '+complete', '+reopen', '+reminder',
             '+tasklist-create', '+tasklist-members', '+tasklist-task-add', '+upload-attachment'},
    'calendar': {'+create', '+update', '+rsvp'},
    'drive': {'+add-comment', '+add-reply', '+update-reply', '+resolve-comment', '+restore-comment', '+member-add',
              '+react-reply', '+apply-permission'},
    'im': {'+chat-create', '+chat-update', '+chat-members-add', '+reactions-create', '+urgent'},
}
LARK_MAIL_CONFIRM = {'+send', '+reply', '+reply-all', '+forward'}
LARK_RAW_WRITES = {'create', 'patch', 'update', 'delete', 'add_members', 'remove_members', 'reply', 'forward', 'add'}


def _lark_outward(rest):
    dom, sub = rest[0], rest[1]
    if sub in LARK_OUTWARD.get(dom, ()):
        return True
    if dom == 'mail' and sub in LARK_MAIL_CONFIRM and '--confirm-send' in rest:
        return True
    if dom == 'base' and re.match(r'^\+record-(create|update|delete|batch|upsert|remove)', sub):
        return True
    # raw resource calls: `lark-cli task tasks create …`, `lark-cli calendar events patch …`, `lark-cli im chat.members create`
    if dom in ('task', 'calendar', 'im', 'mail') and len(rest) > 2 and not sub.startswith('+') and rest[2] in LARK_RAW_WRITES:
        return True
    return False


def _is_apply_helper(t):
    return os.path.basename(t) in ensure().apply_helpers


def _apply_helper(seg, i):
    """A local ticket helper named in `[send] apply_helpers`:
    `<helper> --apply comment|transition|sync-cb|clone|attach …` posts; without --apply it only prints."""
    rest = seg[i + 1:]
    if '--apply' not in rest:
        return None
    words = [w for w in rest if w != '--apply']
    sub = next((w for w in words if not w.startswith('-')), '')
    if sub not in ('comment', 'transition', 'sync-cb', 'clone', 'attach'):
        return None
    args = [w for w in words if w != sub]
    body = next((w for w in args[1:] if not w.startswith('-')), None) if sub in ('comment', 'sync-cb') else None
    text = _read(os.path.expanduser(body[1:])) if body and body.startswith('@') else body
    name = re.sub(r'\.(py|sh)$', '', os.path.basename(seg[i]))
    return {'kind': 'jira', 'target': f"{name} {sub} {' '.join(args[:2])}".strip(),
            'text': text or ' '.join(args)}


def _other_http(seg, i, command):
    """wget --post-data / httpie `http POST url` / xh to an API host."""
    base = os.path.basename(seg[i])
    rest = seg[i + 1:]
    if base == 'wget':
        o = _opts(rest)
        write = any(k in o for k in ('--post-data', '--post-file', '--body-data', '--body-file')) or \
            (_first(o, '--method') or '').upper() in WRITE_METHODS
        hit = _url_hit([u for u in o.get('', []) if '://' in u or u.startswith('$')], command) if write else None
    else:
        meth = next((w.upper() for w in rest[:3] if w.upper() in WRITE_METHODS), None)
        write = meth is not None or any('=' in w and not w.startswith('-') for w in rest[1:])
        hit = _url_hit([u for u in rest if '://' in u or u.startswith('$') or re.match(r'^[\w.-]+\.(net|com|cn)/', u)],
                       command) if write else None
    if not hit:
        return None
    return {'kind': hit[1] if hit[1] != 'lark' else 'api', 'target': f'{base} {hit[0].split("://", 1)[-1][:120]}',
            'text': ' '.join(rest)}


def _web_json(seg, i):
    """the web plugin's `json` mode (request on stdin) sends a chat message as me."""
    if i + 1 < len(seg) and seg[i + 1] == 'json':
        return {'kind': 'web', 'target': 'web:（json 请求，见命令）', 'text': None}
    return None


def _git_repo(cwd):
    try:
        out = subprocess.run(['git', '-C', cwd or '.', 'remote', 'get-url', 'origin'], capture_output=True, text=True,
                             timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''
    m = re.search(r'[:/]([^/:]+/[^/]+?)(\.git)?$', out)
    return m.group(1) if m else ''


def _self_target(tgt):
    st = ensure()
    return tgt in {f'user:{x}' for x in (st.me_cli_id, st.me_lark_open_id) if x}


def classify(command, cwd=None):
    """Return (posts, refusal). posts = [{kind, target, text}] the command would send;
    refusal = why it can't run at all (a script posting from inside, a new topic where none may be started)."""
    ensure()
    raw, command = command, strip_heredocs(command)
    posts = []
    for tgt, text, via in sendguard.parse_sends(command):
        if _self_target(tgt):
            continue
        posts.append({'kind': 'web' if via == 'web' else 'lark', 'target': tgt, 'text': text, 'needs_body': True})
    lark_names = sendguard._lark_cli_names()
    web_names = sendguard._web_plugin_names()
    outs = _outputs(command, cwd)
    for seg, scwd in _seg_cwds(command, cwd):
        for i, t in enumerate(seg):
            base = os.path.basename(t)
            got = None
            if base == 'gh':
                got = _gh(seg, i, scwd, outs)
            elif base == 'curl':
                got = _curl(seg, i, scwd, command, outs)
            elif base in ('wget', 'http', 'https', 'xh', 'xhs'):
                got = _other_http(seg, i, command)
            elif _is_apply_helper(t):
                got = _apply_helper(seg, i)
            elif base in web_names:
                got = _web_json(seg, i)
            elif base in lark_names or t in lark_names:
                got = _lark_other(seg, i)
            if got:
                posts.append(got)
    refusal = None
    for p in posts:
        if p['kind'] == 'lark' and p['target'].startswith('chat:') and p['target'][5:] in ensure().no_new_topics:
            refusal = (f"这个群（{chat_name(p['target'][5:]) or p['target'][5:]}）不能开新话题：{ensure().me_name or '我'}标过这里没有要找的人"
                       f"（要找的人不在这个群）。不要在这里发，先查清楚对方实际在哪个群或工单里，把目标写进报告交给{ensure().me_name or '我'}定。")
    if not posts and _script_posts(raw, cwd, command):
        refusal = ('这条命令在脚本里对外发东西（Jira 评论/流转、GitHub 评论/PR、Lark 消息），发之前没法把内容给'
                   f"{ensure().me_name or '我'}审。改成一条直接的 curl / gh / lark-cli 命令再发，决策箱会把它暂存给"
                   f"{ensure().me_name or '我'}审；脚本里只做读取。")
    return posts, refusal


def _interp_seg(seg):
    """index of the interpreter word in a segment (python3 x.py / env A=1 node x.js), else None."""
    for i, t in enumerate(seg[:4]):
        if INTERPRETERS.match(os.path.basename(t)):
            return i
        if not (t in ('env', 'exec', 'time', 'nohup', 'caffeinate', 'timeout') or re.match(r'^\w+=', t) or t.isdigit()):
            return None
    return None


def _script_posts(raw, cwd, command=None):
    """Does an interpreter in this command post from inside? Only interpreter segments are read (their inline
    code, the script files they run, and a heredoc fed to them); `cat > f` of text that mentions a post is not."""
    command = strip_heredocs(raw) if command is None else command
    texts = []
    for seg in _segments(command):
        k = _interp_seg(seg)
        if k is None or any(_is_apply_helper(t) for t in seg):
            continue                      # a configured helper is read as a command of its own (_apply_helper)
        if seg[k + 1:k + 2] == ['-n'] and re.match(r'^(ba|z)?sh$', os.path.basename(seg[k])) \
                or seg[k + 1:k + 3] in (['-m', 'py_compile'], ['-m', 'compileall']):
            continue                      # a syntax check reads the script without running it
        texts.append(' '.join(seg))
        for t in seg[k + 1:k + 4]:
            f = _file_arg(t, cwd)
            if f:
                texts.append(_read(f) or '')
    if re.search(r'(^|[;&|]\s*)(python[0-9.]*|node|bash|sh|zsh|ruby|perl)\b[^\n]*<<', raw, re.M):
        texts.append(raw)
    blob = '\n'.join(texts)
    return bool(blob) and bool(SCRIPT_POSTS_ANY.search(blob) or all(r.search(blob) for r in SCRIPT_POSTS))


def chat_name(chat_id):
    cli = ensure().lark_cli
    try:
        out = subprocess.run([cli, 'im', 'chats', 'get', '--params', json.dumps({'chat_id': chat_id}), '--as', 'user'],
                             capture_output=True, text=True, timeout=8).stdout
        d = json.loads(out)
        d = d.get('data') or d
        return str(d.get('name') or ('（私聊）' if d.get('chat_mode') == 'p2p' else ''))
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return ''


def _msg_where(mid):
    """被回复的那条消息在哪个群 / 和谁的私聊；查不到返回空串。"""
    try:
        out = subprocess.run([ensure().lark_cli, 'im', '+messages-mget', '--message-ids', mid, '--as', 'user', '--no-reactions'],
                             capture_output=True, text=True, timeout=8).stdout
        msgs = (json.loads(out).get('data') or {}).get('messages') or []
        cid = msgs[0].get('chat_id') if msgs else ''
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError, IndexError):
        return ''
    if not cid:
        return ''
    n = chat_name(cid)
    if n == '（私聊）':
        who = p2p_partner(cid)
        return f'和 {who} 的私聊' if who else '私聊'
    return f'群「{n}」' if n else ''


def p2p_partner(chat_id):
    """一对一会话里对方的名字（不是我的那个成员）；查不到返回空串。"""
    st = ensure()
    mine = {x for x in (st.me_cli_id, st.me_lark_open_id) if x}
    names = {a.lower() for a in [*st.me_aliases, st.me_name] if a}
    try:
        out = subprocess.run([st.lark_cli, 'im', 'chat.members', 'get', '--params', json.dumps({'chat_id': chat_id}),
                              '--as', 'user'], capture_output=True, text=True, timeout=8).stdout
        items = (json.loads(out).get('data') or {}).get('items') or []
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return ''
    others = [m.get('name') or '' for m in items
              if m.get('member_id') not in mine and (m.get('name') or '').lower() not in names]
    return others[0] if len(others) == 1 else ''


def _target_name(p):
    if p.get('name'):
        return p['name']
    t = p['target']
    if t.startswith('chat:'):
        n = chat_name(t[5:])
        if n == '（私聊）':
            who = p2p_partner(t[5:])
            return f'私聊 {who}' if who else f'私聊会话 {t[5:]}'
        return f'群「{n}」' if n else f'群 {t[5:]}'
    if t.startswith('web:'):
        return f'会话「{t[4:]}」（网页版）'
    if t.startswith('msg:'):
        where = _msg_where(t[4:])
        return f'回复到{where}的话题（消息 {t[4:]}）' if where else f'话题回复（消息 {t[4:]}）'
    if t.startswith('user:'):
        return f'私聊 {t[5:]}'
    if p.get('kind') == 'jira':
        m = re.match(r'^(\w+) (?:([A-Z][A-Z0-9]+-\d+) )?\S*?/issue(?:/[A-Z][A-Z0-9]+-\d+)?(/\w+)?', t)
        if m:
            method, key, sub = m.group(1), m.group(2) or '', m.group(3) or ''
            what = {('POST', '/comment'): '加评论', ('PUT', '/comment'): '改评论', ('DELETE', '/comment'): '删评论',
                    ('POST', '/transitions'): '流转状态', ('PUT', ''): '改字段', ('POST', ''): '新建工单',
                    ('DELETE', ''): '删除工单', ('POST', '/remotelink'): '加链接', ('POST', '/worklog'): '记工时'}.get((method, sub))
            if what:
                return f"Jira {key + ' ' if key else ''}{what}"
    return t


# ---------- hold / list / release ----------

def _raw_paths(t):
    """The bare path strings a token reads from: '@p', 'field=@p', '$(cat p)' or a plain p."""
    m = re.match(r'^\$\(\s*cat\s+([^\s)]+)\s*\)$', t.strip())
    if m:
        return [m.group(1)]
    if '=@' in t:
        return [t.split('=@', 1)[1]]
    if t.startswith('@'):
        return [t[1:]]
    return [t]


def _snapshot(command, cwd, dest):
    """Copy every data file the command reads into dest and point the command at the copies."""
    copies, by_file, outs = {}, {}, _outputs(command, cwd)
    for seg, scwd in _seg_cwds(command, cwd):
        for t in seg[1:]:
            for cand in _raw_paths(t):
                f = _file_arg(cand, scwd) if cand and cand not in copies else None
                if not f or os.access(f, os.X_OK) or os.path.normpath(f) in outs or f.startswith(held_dir() + os.sep):
                    continue
                if f not in by_file:
                    os.makedirs(dest, exist_ok=True)
                    by_file[f] = os.path.join(dest, f'{len(by_file) + 1}-{os.path.basename(f)}')
                    shutil.copyfile(f, by_file[f])
                copies[cand] = by_file[f]
    for orig in sorted(copies, key=len, reverse=True):
        command = re.sub(r'(?<![\w/.-])' + re.escape(orig) + r'(?![\w/.-])', lambda _m, c=copies[orig]: shlex.quote(c), command)
    return command


def hold(command, item, run, cwd, posts, now=None, text=None):
    now = time.time() if now is None else now
    with _conn() as c:
        pid = c.execute("INSERT INTO held_posts(at, item, run, kind, target, target_name, text, command, cwd, state) "
                        "VALUES (?,?,?,?,?,?,?,?,?, 'held')",
                        (now, item, None if run is None else str(run), ','.join(sorted({p['kind'] for p in posts})),
                         ' + '.join(p['target'] for p in posts), ' + '.join(_target_name(p) for p in posts),
                         '\n\n'.join(p['text'] or '（正文在命令里，见下方命令）' for p in posts), command, cwd)).lastrowid
    snap = _snapshot(command, cwd, os.path.join(held_dir(), str(pid)))
    if snap != command:
        # texts were read before the snapshot; re-read from the copies so the review matches what will be sent
        posts2, _ = classify(snap, cwd)
        _fill_bodies(posts2, snap, cwd)
        with _conn() as c:
            c.execute('UPDATE held_posts SET command=?, text=? WHERE id=?',
                      (snap, '\n\n'.join(p['text'] or '（正文在命令里，见下方命令）' for p in posts2 or posts), pid))
    if text:                   # the caller's own copy of what goes out (a scheduled job's message file)
        with _conn() as c:
            c.execute('UPDATE held_posts SET text=? WHERE id=?', (text, pid))
    return pid


def get(pid):
    with _conn() as c:
        r = c.execute('SELECT * FROM held_posts WHERE id=?', (pid,)).fetchone()
    return dict(r) if r else None


def held_for(item):
    with _conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM held_posts WHERE item=? AND state='held' ORDER BY id", (item,))]


# ---------- MCP tools (the run hook also sees mcp__* calls) ----------

# servers whose write tools stay on this machine or in my own space
MCP_LOCAL_SERVERS = {'git', 'context7', 'claude_ai_Claude_Docs', 'sqlite', 'fetch', 'apollo'}
MCP_WRITE_WORDS = {'create', 'update', 'delete', 'send', 'post', 'publish', 'merge', 'deploy', 'patch', 'set', 'add',
                   'remove', 'release', 'trigger', 'upload', 'reply', 'write', 'edit', 'comment', 'transition',
                   'acknowledge', 'forward', 'invite', 'assign', 'share'}
# hosts where a click or keystroke in the browser can post as me (chat, tickets, PRs, mail)
OUTWARD_WEB = re.compile(r'(larksuite\.com|feishu\.cn|larkoffice\.com|atlassian\.net|github\.com|mail\.google\.com'
                         r'|outlook\.(office|live)\.com|slack\.com)', re.I)
BROWSER_READS = {'browser_navigate', 'browser_navigate_back', 'browser_snapshot', 'browser_take_screenshot',
                 'browser_console_messages', 'browser_network_requests', 'browser_network_request', 'browser_wait_for',
                 'browser_find', 'browser_tabs', 'browser_resize', 'browser_close', 'browser_emulate_media',
                 'browser_hover'}


def _mcp_writes(tool):
    return bool(MCP_WRITE_WORDS & {w.lower() for w in re.split(r'[_\-]|(?<=[a-z])(?=[A-Z])', tool) if w})


def _nav_file(run):
    return os.path.join(held_dir(), f'nav-{run}.txt')


def gate_tool(name, inp, item, run):
    """The run hook's check for MCP tools. Returns a refusal for the agent, or None to let the call run.
    An MCP call can't be stored and replayed as a shell command, so outward writes are refused with the
    plain command to use instead (that one is then held for review like any other post)."""
    if not name.startswith('mcp__') or not ensure().send_review:
        return None
    parts = name.split('__')
    server, tool = (parts[1] if len(parts) > 2 else ''), parts[-1]
    me = ensure().me_name or '我'
    inp = inp if isinstance(inp, dict) else {}
    if 'playwright' in server:
        if tool in ('browser_navigate', 'browser_tabs') and isinstance(inp.get('url'), str):
            os.makedirs(held_dir(), exist_ok=True)
            with open(_nav_file(run), 'w') as f:
                f.write(inp['url'])
            return None
        if tool in BROWSER_READS:
            return None
        try:
            last = open(_nav_file(run)).read()
        except OSError:
            last = ''
        if OUTWARD_WEB.search(last) or OUTWARD_WEB.search(json.dumps(inp, ensure_ascii=False)):
            return (f'决策箱没有执行这一步：在 Lark/Jira/GitHub/邮箱网页里点按、输入可能以{me}的名义发出内容，发之前{me}看不到。'
                    f'网页里只做读取（打开、截图、快照）；要发的内容改用一条直接的 lark-cli / gh / curl 命令，决策箱会暂存给{me}审。')
        return None
    if server in MCP_LOCAL_SERVERS or not _mcp_writes(tool):
        return None
    return (f'决策箱没有执行 {name}：通过 MCP 工具对外写入（发消息、评论、建单/改单、告警、部署记录等）{me}发出前看不到。'
            f'要发的内容改用一条直接的 lark-cli / gh / curl 命令，决策箱会原样暂存给{me}审；拿不准的写进报告交给{me}定。')


def gate(command, item, run, cwd):
    """The run hook's check. Returns a message for the agent (the command is not run), or None to let it run."""
    posts, refusal = classify(command, cwd)
    if refusal:
        return '决策箱没有执行这条命令：' + refusal
    if not posts or not ensure().send_review:
        return None
    plain = strip_heredocs(command)
    if LOOP.search(plain) or VAR_FILE.search(plain):
        return ('决策箱没有执行这条命令：外发命令里用了循环或用变量拼出的文件，审的时候看不到每一条实际发什么。'
                '改成一条命令只发一条，对象和正文文件都写死，分几次发。')
    blind = _fill_bodies(posts, command, cwd)
    if blind:
        return ('决策箱没有执行这条命令：要发出的正文读不出来（' + '；'.join(_target_name(p) for p in blind) + '），'
                f"没法给{ensure().me_name or '我'}审。把正文写进文件，用 @文件 / --body-file / $(cat 文件) 引用，"
                '或者直接写在命令里，再发一次。')
    pid = hold(command, item, run, cwd, posts)
    if os.environ.get('DBOX_SURFACE_HELD'):
        # a scheduled job's agent (launchd), not a dbox run: nothing re-generates the item's options afterwards
        try:
            surface(item, pid, run)
        except Exception:  # noqa: BLE001 — the post stays held either way; it shows on the next options
            pass
    me = ensure().me_name or '我'
    where = '；'.join(_target_name(p) for p in posts)
    return (f'决策箱没有发出这条：对外发出的内容（Lark 消息、Jira 评论/字段/流转、GitHub PR/issue/评论/评审）都要{me}先审。'
            f'已原样暂存为待审外发 #{pid}（发到：{where}），{me}看过后由决策箱按这条命令原样发出。'
            f'不要换别的方式发、不要重试；继续做不依赖它的步骤。done 里写「已提交待审外发 #{pid}：发到哪、说了什么、为什么发到这里」，'
            f'next 写「等{me}审外发 #{pid}」。依赖这条发出才能做的步骤不要做，写进报告。')


def _looks_failed(out):
    return bool(re.search(r'"ok"\s*:\s*false|"errorMessages"\s*:\s*\[\s*"|"errors"\s*:\s*\{\s*"|HTTP/[\d.]+\s+[45]\d\d'
                          r'|^(gh|error|fatal):', out, re.I | re.M))


def release(pid):
    """Run a held post's stored command as is. Returns (ok, short result)."""
    r = get(pid)
    if not r:
        return False, f'没有待审外发 #{pid}'
    if r['state'] != 'held':
        return r['state'] == 'sent', f"#{pid} 已经是「{STATE_LABEL.get(r['state'], r['state'])}」"
    posts, refusal = classify(r['command'], r['cwd'])
    if refusal:
        return False, refusal
    sends = sendguard.parse_sends(r['command'])
    for tgt, text, _via in sends:
        ok, why = sendguard.check(tgt, text, r['item'], None, again=True)
        if not ok:
            return False, why
    rows = [sendguard.reserve(tgt, text, r['item'], None, f'{via}（审后发出 #{pid}）') for tgt, text, via in sends]
    if os.environ.get('DBOX_DRYRUN_SEND'):
        ok, out = True, '（演练，没有真的发出）'
    else:
        env = {k: v for k, v in os.environ.items() if k not in ('DBOX_RUN_ID', 'DBOX_ITEM')}
        env['PATH'] = os.pathsep.join([os.path.expanduser('~/bin'), '/opt/homebrew/bin', *ensure().path_extra, env.get('PATH', '')])
        cwd = r['cwd'] if r['cwd'] and os.path.isdir(r['cwd']) else os.path.expanduser('~')
        try:
            p = subprocess.run([os.environ.get('SHELL') or '/bin/zsh', '-lc', r['command']], cwd=cwd, env=env,
                               capture_output=True, text=True, timeout=180)
            out = ((p.stdout or '') + (p.stderr or ''))[-3000:]
            ok = p.returncode == 0 and not _looks_failed(out)
        except (OSError, subprocess.SubprocessError) as e:
            ok, out = False, f'{type(e).__name__}: {e}'
    for rid in rows:
        sendguard.settle(rid, ok)
    with _conn() as c:
        c.execute('UPDATE held_posts SET state=?, result=?, done_at=? WHERE id=?',
                  ('sent' if ok else 'failed', out[-2000:], time.time(), pid))
    tail = re.sub(r'\s+', ' ', out.strip())[-160:]
    return ok, (f"已发出待审外发 #{pid}（{r['target_name'] or r['target']}）" + (f'：{tail}' if tail else '')) if ok \
        else f'#{pid} 没发出：{tail or "命令失败"}'


def drop(pid=None, item=None):
    with _conn() as c:
        if pid is not None:
            return c.execute("UPDATE held_posts SET state='dropped', done_at=? WHERE id=? AND state='held'",
                             (time.time(), pid)).rowcount
        return c.execute("UPDATE held_posts SET state='dropped', done_at=? WHERE item=? AND state='held'",
                         (time.time(), item)).rowcount


# ---------- options ----------

def is_post_option(o):
    return any(isinstance(a, dict) and a.get('type') in ('post', 'post_drop') for a in o.get('actions') or [])


def review_text(r, limit=None):
    """What the review screen shows for a held post: who it goes to, the whole text, then the whole command.
    Nothing is cut by default — what I approve has to be all of what goes out. A caller with a size limit (a Lark
    card) passes `limit` and gets a visible note saying the text was cut and where to read all of it."""
    body = r['text'] or ''
    if limit and len(body) > limit:
        body = body[:limit] + '\n' + cut_note(len(body), limit, r['id'] if 'id' in r.keys() else None)
    state = r['state'] if 'state' in r.keys() else 'held'
    if state != 'held':
        body = f"（这条已经是「{STATE_LABEL.get(state, state)}」，选它不会再发）\n" + body
    return f"发到：{r['target_name'] or r['target']}\n正文：\n{body}\n\n命令（审过后原样执行）：{r['command']}"


def cut_note(total, shown, pid=None):
    """The line shown where a held post's text had to be cut (Lark cards have a size limit; the dbox review
    screen never cuts): how much is missing and where to read all of it."""
    how = f'，或在终端运行 dbox held {pid}' if pid else ''
    return f'…（正文已截断：共 {total} 字，这里只显示前 {shown} 字。完整内容请在 dbox 审阅页看{how}）'


def clip(text, n, pid=None):
    """Cut a held post's review text to `n` characters for a place with a size limit, saying so when it does."""
    text = text or ''
    return text if len(text) <= n else text[:n] + '\n' + cut_note(len(text), n, pid)


def show(pid):
    """Everything about one held post, uncut: what `dbox held <id>` prints."""
    r = get(pid)
    if r is None:
        return None
    head = f"#{r['id']} · {r['item'] or '—'} · run {r['run'] or '—'} · {STATE_LABEL.get(r['state'], '待审')}"
    return head + '\n' + review_text(r)


def _option_target(h):
    """'Jira PS-7 加评论' / '群「x」' already say what kind of post it is; a bare target gets the kind in front."""
    name = h['target_name'] or h['target']
    name = name if len(name) <= 80 else name[:79] + '…'      # the review text below always has it in full
    kind = KIND_LABEL.get(h['kind'].split(',')[0], h['kind'])
    return name if name.startswith(('Jira', '群', '私聊', '回复到', '会话', 'GitHub', '多维表格')) else f'{kind} → {name}'


def with_held_options(item, options):
    """Put one 'send after review' option per held post (and one 'drop them all') in front of the generated ones."""
    held = held_for(item) if item else []
    rest = [o for o in options if not is_post_option(o)]
    if not held:
        return rest
    front = [{'label': f"审过后发出 #{h['id']}：{_option_target(h)}",
              'why': f"run {h['run']} 想发、被暂存待审；看清发到哪、说了什么再选", 'actions': [
                  {'type': 'post', 'id': h['id'], 'text': review_text(h)}]} for h in held]
    front.append({'label': f"这 {len(held)} 条外发都不发" if len(held) > 1 else f"不发 #{held[0]['id']}",
                  'why': '内容或发送对象不对：放弃，不会发出', 'actions': [{'type': 'post_drop'}]})
    return front + rest


# ---------- scheduled jobs (launchd) ----------

def surface(item, pid, run):
    """Make a post held outside an agent run show up on its item right away: note it on the item, move the item
    to「轮到我」, and re-store the item's latest options with the held ones in front (no new agent call).
    A scheduled job's hold happens while nothing regenerates the item's options, so without this the held post
    would wait until the item's situation next changes."""
    from . import agent, core
    r = get(pid) or {}
    try:
        with core.locked(timeout=30):
            db = core.load()
            it = next((x for x in db['items'] if x['id'] == item), None)
            if it is None:
                return False
            it.setdefault('history', []).append({'at': core.ts(), 'by': 'agent', 'note':
                f"定时任务 {run} 暂存待审外发 #{pid}（发到：{r.get('target_name') or r.get('target')}）"})
            if it.get('status') != 'todo':
                it['status'] = 'todo'
            core.save(db)
    except TimeoutError:
        return False
    with agent._conn() as c:
        row = c.execute("SELECT summary, situation, options_json FROM generations WHERE item_id=? AND kind='suggest' "
                        'ORDER BY id DESC LIMIT 1', (item,)).fetchone()
    prev = {'summary': row[0], 'situation': row[1], 'options': json.loads(row[2] or '[]')} if row else \
        {'summary': '定时任务想发出的内容，审过再发', 'situation': '定时任务（launchd）里要对外发出的内容都暂存在这里，选「审过后发出」才会原样发出。', 'options': []}
    agent.cache_put(item, agent.basis(it), dict(prev, model='postgate'), now_ts=core.ts())
    return True


def hold_cli(argv):
    """python -m dbox.engine.postgate hold --item D9 --run nightly-report [--cwd DIR] -- <command...>

    Store the command as a held post instead of running it (a single argument is taken as a whole shell command,
    several as argv). Prints `held #N`; exit 0 = held, 2 = refused (a script posting from inside, a no-topic chat)."""
    import argparse
    ap = argparse.ArgumentParser(prog='python -m dbox.engine.postgate hold')
    ap.add_argument('--item', required=True)
    ap.add_argument('--run', required=True)
    ap.add_argument('--cwd', default=None)
    ap.add_argument('--target', default=None, help='shown as「发到」when the command itself does not say')
    ap.add_argument('--text-file', default=None, help='shown as the text when the command itself does not carry it')
    ap.add_argument('--no-surface', action='store_true')
    a, rest = ap.parse_known_args(argv)
    if rest[:1] == ['--']:
        rest = rest[1:]
    if not rest:
        ap.error('missing the command to hold (after --)')
    command = rest[0] if len(rest) == 1 else shlex.join(rest)
    cwd = os.path.abspath(a.cwd or os.getcwd())
    posts, refusal = classify(command, cwd)
    if refusal:
        print('没有暂存：' + refusal, file=sys.stderr)
        return 2
    text = _read(a.text_file) if a.text_file else None
    if not posts:
        # the caller knows this posts (a Base record, a webhook) even if the command's shape is not one we parse
        posts = [{'kind': 'api', 'target': a.target or '（见命令）', 'text': text}]
    elif a.target:
        posts = [dict(p, target=a.target, name=None) for p in posts]     # the caller's name wins over a parsed one
    pid = hold(command, a.item, a.run, cwd, posts, text=text)
    shown = False if a.no_surface else surface(a.item, pid, a.run)
    print(f'held #{pid}' + ('' if shown else '（未能立即刷新事项选项，下次出选项时出现）'))
    return 0


def main(argv=None):
    a = sys.argv[1:] if argv is None else argv
    if a[:1] == ['hold']:
        return hold_cli(a[1:])
    if a[:1] == ['release'] and len(a) > 1:
        ok, msg = release(int(a[1]))
        print(msg)
        return 0 if ok else 1
    if a[:1] == ['show'] and len(a) > 1:
        text = show(int(a[1].lstrip('#')))
        print(text if text is not None else f'没有待审外发 #{a[1]}')
        return 0 if text is not None else 1
    if a[:1] == ['list']:
        for r in (held_for(a[1]) if len(a) > 1 else []):
            print(f"#{r['id']} {r['run']} → {r['target_name'] or r['target']}")
        return 0
    print(hold_cli.__doc__)
    return 0


if __name__ == '__main__':
    sys.exit(main())
