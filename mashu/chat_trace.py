"""聊天「详细」模式的数据：把会话记录（Claude 的 jsonl、Codex 的 rollout）整理成 轮次 → 区块。

只读记录文件，不另存一份。每个区块带版本号 (记录时间毫秒, 文件位置)：同一份记录无论何时解析都一样，
所以服务重启、断线重连后，客户端拿着游标就能接着取，不丢也不重（同一个区块按 id 覆盖）。
大段内容先截断，要看全再按位置回读那一行。所有文字出口前打码。
"""
import collections
import json
import re
import threading
import traceback
from pathlib import Path

import accounts as acct
import live_parsers as lp

PREVIEW = 2000                   # 输入、输出、差异在列表里最多给这么多字
DETAIL_PAGE = 100_000            # 点开看全时一页的字数
PAGE_TURNS = 10
MAX_BLOCKS = 200                 # 一次增量最多给多少个区块
FILE_TOOLS = ('Edit', 'Write', 'MultiEdit', 'NotebookEdit')
SUBTASK_TOOLS = ('Agent', 'Task')
CACHE_LOGS = 32

# ---------- 打码 ----------

_PEM = re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)', re.S)
_SHAPES = re.compile(
    r'\bsk-[A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}|\bxox[abprs]-[A-Za-z0-9-]{10,}'
    r'|\bAKIA[0-9A-Z]{16}\b|\bAIza[0-9A-Za-z_-]{30,}|\bmcp2_[A-Za-z0-9_-]{8,}|\bglpat-[A-Za-z0-9_-]{16,}|\bnpm_[A-Za-z0-9]{30,}')
_BEARER = re.compile(r'(?i)\b(bearer|basic)(\s+)([A-Za-z0-9._~+/=-]{12,})')
_URL_USER = re.compile(r'(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@"\']+:[^/\s@"\']+@')
_URL_QUERY = re.compile(r'(?i)([?&](?:token|access_token|refresh_token|api[_-]?key|key|secret|password|signature|sig|ticket)=)[^&\s"\'<>]+')
# 名字像密钥的赋值：JSON 字段、请求头、环境变量、配置行
_ASSIGN = re.compile(
    r'(?i)((?<![A-Za-z0-9])[A-Za-z0-9_.-]*?(?:token|secret|password|passwd|pwd|api[_-]?key|access[_-]?key|private[_-]?key|authorization|cookie)'
    r'(?:[_-](?:value|id|key))?\\?["\']?\s*[:=]\s*\\?["\']?)([^\s"\'\\,;&{}]{6,})')


def _assigned(m):
    value = m.group(2)
    # 表达式、变量引用、路径、纯数字（额度、上限这类）不是密钥
    if re.fullmatch(r'\d+(\.\d+)?|[$/~<].*|.*[()\[\]].*|(?i:bearer|basic|true|false|null|none|required|hidden|str|string)|\[已隐藏\].*', value):
        return m.group(0)
    return m.group(1) + '[已隐藏]'


def redact(text, extra=()):
    out = str(text or '')
    if not out:
        return ''
    for secret in extra:
        if secret and len(secret) >= 8:
            out = out.replace(secret, '[已隐藏]')
    out = _PEM.sub('[私钥已隐藏]', out)
    out = _SHAPES.sub('[已隐藏]', out)
    out = acct.redact(out)
    out = _BEARER.sub(r'\1\2[已隐藏]', out)
    out = _URL_USER.sub(r'\1[已隐藏]@', out)
    out = _URL_QUERY.sub(r'\1[已隐藏]', out)
    return _ASSIGN.sub(_assigned, out)


def clip(text, limit=PREVIEW, tail=0):
    """返回 (截过的文字, 是否截断, 全文字数)。tail：另外保留结尾（命令输出的结论常在最后）。"""
    n = len(text)
    if n <= limit:
        return text, False, n
    if not tail:
        return text[:limit], True, n
    return text[:limit - tail] + '\n…（中间省略）…\n' + text[-tail:], True, n


# ---------- 原文取法（解析和「看全部」共用）----------

def _result_text(content):
    if isinstance(content, str):
        return content
    parts = []
    for b in content or []:
        if isinstance(b, dict):
            if b.get('type') == 'text':
                parts.append(str(b.get('text') or ''))
            elif b.get('type') == 'image':
                parts.append('[图片]')
        elif isinstance(b, str):
            parts.append(b)
    return '\n'.join(parts)


def _input_text(name, params):
    """工具输入给人看的样子：命令就是命令，其它按 名: 值 列出。"""
    if not isinstance(params, dict):
        return str(params or '')
    if name == 'Bash' and params.get('command'):
        return str(params['command'])
    lines = []
    for k, v in params.items():
        v = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        lines.append(f'{k}: {v}')
    return '\n'.join(lines)


def _title(name, params):
    params = params if isinstance(params, dict) else {}
    for key in ('description', 'file_path', 'notebook_path', 'path', 'pattern', 'query', 'url', 'command', 'prompt', 'skill'):
        v = params.get(key)
        if v:
            return lp.first_line(str(v), 120)
    return ''


def _file_change(name, params, result, failed):
    """编辑工具这次改了什么。失败的不算改动。"""
    if failed or name not in FILE_TOOLS or not isinstance(params, dict):
        return None, ''
    path = str(params.get('file_path') or params.get('notebook_path') or '')
    if not path:
        return None, ''
    result = result if isinstance(result, dict) else {}
    action, lines = 'edit', []
    for hunk in result.get('structuredPatch') or []:
        if isinstance(hunk, dict):
            lines.append(f'@@ -{hunk.get("oldStart")},{hunk.get("oldLines")} +{hunk.get("newStart")},{hunk.get("newLines")} @@')
            lines += [str(x) for x in hunk.get('lines') or []]
    if result.get('type') == 'create' or (name == 'Write' and not lines):
        action = 'create' if result.get('type') != 'update' else 'edit'
        lines = lines or ['+' + x for x in str(params.get('content') or '').splitlines()]
    if not lines:
        old, new = str(params.get('old_string') or ''), str(params.get('new_string') or params.get('new_source') or '')
        lines = ['-' + x for x in old.splitlines()] + ['+' + x for x in new.splitlines()]
    added = sum(x.startswith('+') for x in lines)
    removed = sum(x.startswith('-') for x in lines)
    return dict(path=path, action=action, added=added, removed=removed), '\n'.join(lines)


# ---------- 解析一份记录 ----------

class Log:
    """一份记录的增量解析结果。只从上次读到的地方往后读，半行留到下次。"""

    def __init__(self, path, provider, extra=()):
        self.path, self.provider, self.extra = Path(path), provider, tuple(extra)
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.offset, self.stamp, self.turns, self.tools, self.seen, self.ident = 0, 0, [], {}, set(), None

    def clean(self, text):
        return redact(text, self.extra)

    def refresh(self):
        with self.lock:
            try:
                st = self.path.stat()
                if (st.st_ino, st.st_dev) != self.ident or st.st_size < self.offset:
                    self.reset()                      # 换了文件或被截短：从头读
                    self.ident = (st.st_ino, st.st_dev)
                if st.st_size == self.offset:
                    return self
                with self.path.open('rb') as f:
                    f.seek(self.offset)
                    for line in f:
                        if not line.endswith(b'\n'):
                            break
                        pos = self.offset
                        self.offset += len(line)
                        try:
                            entry = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(entry, dict):
                            (self._codex if self.provider == 'codex' else self._claude)(entry, pos)
            except OSError:
                pass
        return self

    def _rev(self, ts, pos):
        if ts:
            self.stamp = max(self.stamp, int(ts * 1000))
        return (self.stamp, pos)

    def _turn(self, ident, ts, rev, text):
        source = 'owner' if '[用户]' in text else ('mail' if '[工作台邮件' in text else 'system')
        value, cut, _ = clip(self.clean(text.replace('[用户] ', '').strip()), 600)
        self.turns.append(dict(id=ident, start=ts, end=None, state='', rev=rev, input=dict(text=value, truncated=cut, source=source),
                               blocks=[], by_id={}, tokens={}))
        return self.turns[-1]

    def _add(self, block, rev):
        if not self.turns:                            # 记录从半轮开始（压缩、恢复）：补一个没有输入的轮次
            self._turn(f'head-{rev[1]}', self.stamp / 1000 or None, rev, '')
        turn = self.turns[-1]
        if block['id'] in turn['by_id']:
            return turn['by_id'][block['id']]
        block['rev'] = rev
        turn['blocks'].append(block)
        turn['by_id'][block['id']] = block
        return block

    def _text_block(self, ident, kind, text, ts, rev, pos, index):
        value, cut, size = clip(self.clean(text), PREVIEW * 4)
        self._add(dict(id=ident, type=kind, at=ts, text=value, truncated=cut, size=size, src=dict(text=(pos, index))), rev)

    def _tool_block(self, ident, name, params, ts, rev, pos, index):
        value, cut, size = clip(self.clean(_input_text(name, params)))
        block = dict(id=ident, type='subtask' if name in SUBTASK_TOOLS else 'tool', at=ts, name=self.clean(name)[:160],
                     title=self.clean(_title(name, params)), input=value, input_truncated=cut, input_size=size,
                     output='', output_truncated=False, output_size=0, state='running', duration_ms=None, files=[],
                     src=dict(input=(pos, index)))
        if block['type'] == 'subtask':
            block['agent'] = str((params or {}).get('subagent_type') or '')
        self.tools[ident] = self._add(block, rev)
        return block

    def _finish_tool(self, ident, text, failed, ts, rev, pos):
        block = self.tools.get(ident)
        if not block:
            return None
        value, cut, size = clip(self.clean(text), PREVIEW, tail=PREVIEW // 4)
        block.update(output=value, output_truncated=cut, output_size=size, state='error' if failed else 'ok', rev=rev,
                     duration_ms=int((ts - block['at']) * 1000) if ts and block['at'] else None)
        block['src']['output'] = (pos, ident)
        return block

    def _claude(self, e, pos):
        if e.get('isSidechain') and not self.path.name.startswith('agent-'):
            return
        kind, uuid = e.get('type'), e.get('uuid')
        if uuid:
            if uuid in self.seen:
                return
            self.seen.add(uuid)
        ts = lp.parse_ts(e.get('timestamp'))
        msg = e.get('message') or {}
        content = msg.get('content')
        if kind == 'user':
            blocks = content if isinstance(content, list) else []
            results = [b for b in blocks if isinstance(b, dict) and b.get('type') == 'tool_result']
            for b in results:
                rev = self._rev(ts, pos)
                block = self._finish_tool(b.get('tool_use_id'), _result_text(b.get('content')), bool(b.get('is_error')), ts, rev, pos)
                if not block:
                    continue
                extra = e.get('toolUseResult')
                if isinstance(extra, dict) and extra.get('agentId'):
                    block['agent_id'] = str(extra['agentId'])
                params = self._raw_input(block)
                change, patch = _file_change(block['name'], params, extra, block['state'] == 'error')
                if change:
                    value, cut, size = clip(self.clean(patch))
                    block['files'] = [dict(change, path=self.clean(change['path']), diff=value, diff_truncated=cut, diff_size=size)]
            if results or e.get('isMeta') or e.get('isCompactSummary'):
                return
            text = content if isinstance(content, str) else '\n'.join(
                str(b.get('text') or '') for b in blocks if isinstance(b, dict) and b.get('type') == 'text')
            text = re.sub(r'<system-reminder>.*?</system-reminder>', '', text, flags=re.S).strip()
            if not text or text.startswith(('<command-', '<local-command', '<bash-')):
                return
            rev = self._rev(ts, pos)
            if text.startswith('[Request interrupted'):
                if self.turns:
                    self.turns[-1].update(state='interrupted', end=ts, rev=rev)
                return
            self._turn(uuid or f'line-{pos}', ts, rev, text)
        elif kind == 'assistant' and isinstance(content, list):
            rev = None
            for i, b in enumerate(content):
                if not isinstance(b, dict):
                    continue
                btype = b.get('type')
                if btype in ('text', 'thinking'):
                    text = str(b.get('text' if btype == 'text' else 'thinking') or '').strip()
                    if text:
                        rev = self._rev(ts, pos)
                        self._text_block(f'{uuid or pos}:{i}', btype, text, ts, rev, pos, i)
                elif btype == 'tool_use' and b.get('id'):
                    rev = self._rev(ts, pos)
                    self._tool_block(b['id'], str(b.get('name') or '工具'), b.get('input') or {}, ts, rev, pos, i)
            if not self.turns:
                return
            turn = self.turns[-1]
            usage = (msg.get('usage') or {}).get('output_tokens')
            if isinstance(usage, int) and msg.get('id'):
                turn['tokens'][msg['id']] = max(usage, turn['tokens'].get(msg['id'], 0))
            reason = msg.get('stop_reason')
            if reason in ('end_turn', 'stop_sequence', 'max_tokens'):
                turn.update(end=ts, rev=self._rev(ts, pos))
            elif reason == 'tool_use' or any(isinstance(b, dict) and b.get('type') == 'tool_use' for b in content):
                turn['end'] = None
        elif kind == 'attachment':
            a = e.get('attachment') or {}
            if a.get('type') == 'queued_command' and self.turns:      # 忙的时候插进来的话
                text = a.get('prompt')
                text = text if isinstance(text, str) else _result_text(text)
                if text.strip():
                    rev = self._rev(ts, pos)
                    self._text_block(f'{uuid or pos}:q', 'input', text.replace('[用户] ', ''), ts, rev, pos, 'queued')

    def _codex(self, e, pos):
        p = e.get('payload') or {}
        kind, ptype = e.get('type'), p.get('type')
        ts = lp.parse_ts(e.get('timestamp'))
        if kind == 'event_msg':
            if ptype == 'task_started':
                rev = self._rev(ts, pos)
                self._turn(str(p.get('turn_id') or f'line-{pos}'), ts, rev, '')
            elif ptype == 'user_message' and self.turns:
                text = str(p.get('message') or '')
                turn = self.turns[-1]
                value, cut, _ = clip(self.clean(text.replace('[用户] ', '').strip()), 600)
                turn.update(input=dict(text=value, truncated=cut, source='owner' if '[用户]' in text else 'system'), rev=self._rev(ts, pos))
            elif ptype in ('task_complete', 'turn_aborted') and self.turns:
                self.turns[-1].update(end=ts, rev=self._rev(ts, pos), state='' if ptype == 'task_complete' else 'interrupted')
            elif ptype in ('agent_message', 'agent_reasoning'):
                text = str(p.get('message') or p.get('text') or '').strip()
                if text:
                    rev = self._rev(ts, pos)
                    self._text_block(f'line-{pos}', 'text' if ptype == 'agent_message' else 'thinking', text, ts, rev, pos, 'event')
        elif kind == 'response_item' and ptype in ('function_call', 'custom_tool_call', 'local_shell_call'):
            name, _, args = lp._codex_call_parts(p)
            ident = str(p.get('call_id') or p.get('id') or f'line-{pos}')
            rev = self._rev(ts, pos)
            block = self._tool_block(ident, name, args, ts, rev, pos, 'codex')
            if name == 'Bash':
                cmd = lp._codex_cmd_str(args.get('cmd') or args.get('command') or '')
                if cmd:
                    value, cut, size = clip(self.clean(cmd))
                    block.update(input=value, input_truncated=cut, input_size=size, title=lp.first_line(self.clean(cmd), 120))
            patch = str(args.get('patch') or p.get('input') or '') if name == 'Edit' else ''
            if patch or (name == 'Edit' and args.get('files')):
                lines = patch.splitlines()
                value, cut, size = clip(self.clean(patch))
                block['files'] = [dict(path=self.clean(str(f)), action='edit', added=sum(x.startswith('+') and not x.startswith('+++') for x in lines),
                                       removed=sum(x.startswith('-') and not x.startswith('---') for x in lines),
                                       diff=value, diff_truncated=cut, diff_size=size)
                                  for f in (args.get('files') or lp.plat.patch_files(patch))[:20]]
        elif kind == 'response_item' and ptype in ('function_call_output', 'custom_tool_call_output'):
            output = p.get('output')
            text = lp._codex_output_text(output.get('content') if isinstance(output, dict) and 'content' in output else output)
            rev = self._rev(ts, pos)
            self._finish_tool(str(p.get('call_id') or ''), text, lp._codex_output_is_error(text), ts, rev, pos)

    # ---------- 回读原文 ----------

    def line(self, pos):
        with self.path.open('rb') as f:
            f.seek(pos)
            return json.loads(f.readline())

    def _raw_input(self, block):
        pos, index = block['src']['input']
        try:
            e = self.line(pos)
            if index == 'codex':
                p = e['payload']
                return lp._codex_call_parts(p)[2] or dict(input=p.get('input') or p.get('arguments'))
            return e['message']['content'][index].get('input') or {}
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return {}

    def full(self, block, part):
        """某个区块某一部分的完整原文（已打码）；没有这一部分返回 None。"""
        src = block['src']
        try:
            if part == 'text' and 'text' in src:
                pos, index = src['text']
                e = self.line(pos)
                if index == 'event':
                    return self.clean(e['payload'].get('message') or e['payload'].get('text') or '')
                if index == 'queued':
                    prompt = e['attachment'].get('prompt')
                    return self.clean(prompt if isinstance(prompt, str) else _result_text(prompt))
                b = e['message']['content'][index]
                return self.clean(b.get('text') or b.get('thinking') or '')
            if part == 'input' and 'input' in src:
                return self.clean(_input_text(block['name'], self._raw_input(block)))
            if part == 'output' and 'output' in src:
                pos, ident = src['output']
                e = self.line(pos)
                if self.provider == 'codex':
                    output = e['payload'].get('output')
                    return self.clean(lp._codex_output_text(output.get('content') if isinstance(output, dict) and 'content' in output else output))
                b = next(b for b in e['message']['content'] if isinstance(b, dict) and b.get('tool_use_id') == ident)
                return self.clean(_result_text(b.get('content')))
            if part == 'diff' and block.get('files'):
                if self.provider == 'codex':
                    p = self.line(src['input'][0])['payload']
                    args = lp._codex_call_parts(p)[2]
                    return self.clean(str(args.get('patch') or p.get('input') or ''))
                pos, _ = src['output']
                return self.clean(_file_change(block['name'], self._raw_input(block), self.line(pos).get('toolUseResult'), False)[1])
        except (OSError, ValueError, KeyError, IndexError, TypeError, StopIteration):
            return None
        return None


_LOGS = collections.OrderedDict()
_LOGS_LOCK = threading.Lock()


def open_log(path, provider, extra=()):
    key = (str(path), provider, tuple(extra))
    with _LOGS_LOCK:
        log = _LOGS.pop(key, None) or Log(path, provider, extra)
        _LOGS[key] = log
        while len(_LOGS) > CACHE_LOGS:
            _LOGS.popitem(last=False)
    return log.refresh()


# ---------- 频道 → 记录 ----------

class Source:
    """一个聊天频道背后的会话记录。studio 由调用方给。"""

    def __init__(self, studio, conn, channel):
        self.S, self.conn, self.channel = studio, conn, str(channel or '')
        self.cams = self._cameras()
        token = self._web_token()
        self.extra = (token,) if token else ()

    def _cameras(self):
        S, ch = self.S, self.channel
        if ch == 'assistant':
            role = 'assistant'
        elif ch.startswith('bot:'):
            role = 'bot'
        elif ch.startswith('worker:'):
            role = 'worker'
        elif '/' in ch:
            role = 'crew'
        else:
            role = 'producer'
        return [c for c in S.rows(self.conn, 'SELECT * FROM cameras WHERE role=? ORDER BY id', role) if S.channel_of(c) == ch]

    def _web_token(self):
        try:
            data = json.loads((self.S.HOME / 'studio.json').read_text())
        except (OSError, ValueError):
            return ''
        found = []

        def walk(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    if 'token' in str(k).lower() and isinstance(v, str):
                        found.append(v)
                    walk(v)
        walk(data)
        return found[0] if found else ''

    def files(self):
        """[(修改时间, 路径, 平台, 机位)]，同一份记录只算最早用它的机位；按修改时间从新到旧。"""
        seen, out = set(), []
        for c in self.cams:
            try:
                provider = self.S.cam_provider(self.conn, c)
                if provider not in ('claude', 'codex'):
                    continue
                path = self.S.transcript_file(self.conn, c)
                if not path or str(path) in seen:
                    continue
                st = Path(path).stat()
            except (OSError, RuntimeError, KeyError, TypeError, ValueError):
                continue
            seen.add(str(path))
            out.append((st.st_mtime, Path(path), provider, c))
        return sorted(out, key=lambda x: x[0], reverse=True)

    def unsupported(self):
        if self.cams:
            provider = self.S.cam_provider(self.conn, self.cams[-1])
            if provider not in ('claude', 'codex'):
                return f'{provider} 的会话只有简洁模式'
        return ''

    # ---------- 轮次 ----------

    def collect(self, enough):
        """从最新的记录往回读，读到 enough(轮次) 为真。返回按开始时间排好的 [(turn, log, cam)]。"""
        found = {}
        for _, path, provider, cam in self.files():
            log = open_log(path, provider, self.extra)
            for turn in list(log.turns):
                found.setdefault(turn['id'], (turn, log, cam))
            if enough(found):
                break
        return sorted(found.values(), key=lambda x: (x[0]['start'] or 0, x[0]['rev']))

    def replies(self, turns):
        """轮次 → 对话里那条回复的消息号。"""
        by_cam = collections.defaultdict(list)
        for turn, log, _ in turns:
            by_cam[str(log.path)].append(turn)
        cam_path = {}
        for c in self.cams:
            try:
                cam_path[c['id']] = str(self.S.transcript_file(self.conn, c))
            except (RuntimeError, KeyError, TypeError, ValueError):
                pass
        out = {}
        for m in self.S.rows(self.conn, 'SELECT id, ts, camera_id FROM messages WHERE channel=? AND kind="reply" '
                                        'ORDER BY id DESC LIMIT 500', self.channel):
            at = self.S._iso_ts(m['ts'])
            mine = [t for t in by_cam.get(cam_path.get(m['camera_id']), ()) if t['start'] and at and t['start'] <= at + 2]
            if mine:
                out.setdefault(max(mine, key=lambda t: t['start'])['id'], m['id'])
        return out

    def header(self, turn, cam, *, latest, reply_id):
        S = self.S
        state = turn['state']
        if not state:
            if turn['end']:
                state = 'done'
            elif latest:
                live = S.one(self.conn, f'SELECT state, last_stop FROM cameras WHERE id=?', self.cams[-1]['id'])
                stopped = (live['last_stop'] or 0) > (turn['start'] or 0) + 0.5
                if live['state'] in ('ended', 'offline'):
                    state = 'interrupted'
                else:
                    state = 'done' if stopped else 'running'
            else:
                state = 'done' if any(b['type'] == 'text' for b in turn['blocks']) else 'interrupted'
        files = {}
        for b in list(turn['blocks']):
            for f in b.get('files') or []:
                item = files.setdefault(f['path'], dict(path=f['path'], action=f['action'], added=0, removed=0))
                item['added'] += f['added']
                item['removed'] += f['removed']
        start, end = turn['start'], turn['end']
        return dict(id=turn['id'], channel=self.channel, camera_id=cam['id'], agent=cam['name'], started_at=_iso(start),
                    ended_at=_iso(end), duration_ms=int((end - start) * 1000) if start and end else None, state=state,
                    input=turn['input'], reply_id=reply_id, files=list(files.values()), tokens_out=sum(turn['tokens'].values()),
                    tools=sum(b['type'] in ('tool', 'subtask') for b in list(turn['blocks'])))


def _iso(ts):
    if not ts:
        return None
    import datetime
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec='milliseconds')


def _block(b, state):
    out = {k: v for k, v in b.items() if k not in ('src', 'rev', 'at', 'agent_id')}
    out['at'] = _iso(b['at'])
    if out.get('state') == 'running' and state != 'running':
        out['state'] = 'interrupted'
    if b['type'] == 'subtask':
        out['steps_available'] = bool(b.get('agent_id'))
    return out


def cursor_text(rev):
    return f'{rev[0]}.{rev[1]}'


def parse_cursor(text):
    m = re.fullmatch(r'(\d{1,16})\.(\d{1,16})', str(text or ''))
    if not m:
        raise ValueError('游标无效')
    return int(m.group(1)), int(m.group(2))


def _newest_rev(turns):
    best = (0, 0)
    for turn, _, _ in turns:
        best = max(best, turn['rev'], *[b['rev'] for b in list(turn['blocks'])])
    return best


def page(studio, conn, channel, *, before='', limit=PAGE_TURNS):
    """一页轮次（旧 → 新）。before = 上一页给的游标，取它更早的。"""
    limit = max(1, min(int(limit), 50))
    src = Source(studio, conn, channel)
    why = src.unsupported()

    def enough(found):
        if not before:
            return len(found) > limit
        anchor = found.get(before)
        return bool(anchor) and sum((t[0]['start'] or 0) < (anchor[0]['start'] or 0) for t in found.values()) > limit

    turns = src.collect(enough)
    cursor = cursor_text(_newest_rev(turns))
    if before:
        index = next((i for i, t in enumerate(turns) if t[0]['id'] == before), None)
        if index is None:
            raise ValueError('没有这一轮')
        turns = turns[:index]
    shown = turns[-limit:]
    replies = src.replies(shown)
    out = []
    for n, (turn, _, cam) in enumerate(shown):
        head = src.header(turn, cam, latest=not before and n == len(shown) - 1, reply_id=replies.get(turn['id']))
        head['blocks'] = [_block(b, head['state']) for b in list(turn['blocks'])]
        out.append(head)
    result = dict(channel=channel, supported=not why, turns=out, before=out[0]['id'] if len(turns) > len(shown) else None,
                  cursor=cursor)
    if why:
        result['reason'] = why
    return result


def by_reply(studio, conn, channel, reply_id):
    """对话里某条回复对应的那一轮；对不上返回空页。"""
    src = Source(studio, conn, channel)
    msg = studio.one(conn, 'SELECT ts FROM messages WHERE id=? AND channel=? AND kind="reply"', reply_id, channel)
    if not msg:
        raise ValueError('没有这条回复')
    at = studio._iso_ts(msg['ts']) or 0
    turns = src.collect(lambda found: any((t[0]['start'] or 0) <= at - 1 for t in found.values()))
    replies = src.replies(turns)
    out = []
    for n, (turn, _, cam) in enumerate(turns):
        if replies.get(turn['id']) == reply_id:
            head = src.header(turn, cam, latest=n == len(turns) - 1, reply_id=reply_id)
            head['blocks'] = [_block(b, head['state']) for b in list(turn['blocks'])]
            out.append(head)
    return dict(channel=channel, supported=not src.unsupported(), turns=out, before=None, cursor=cursor_text(_newest_rev(turns)))


def changes(studio, conn, channel, cursor, *, limit=MAX_BLOCKS):
    """游标之后变过的区块（按版本从旧到新，同一个区块再出现就是覆盖）。
    返回 dict(blocks, turns, latest, cursor, more)：turns 是这些区块所在轮次的当前头；latest 是最新一轮的头（状态可能没有新记录也会变）。
    """
    after = parse_cursor(cursor)
    src = Source(studio, conn, channel)

    def enough(found):
        # 一直读到出现一轮完全在游标之前的：更早的记录不会再有新内容
        return any(t[0]['rev'] <= after and all(b['rev'] <= after for b in list(t[0]['blocks'])) for t in found.values())

    turns = src.collect(enough)
    changed = []
    for n, (turn, _, _) in enumerate(turns):
        if turn['rev'] > after:
            changed.append((turn['rev'], n, None))
        changed += [(b['rev'], n, b) for b in list(turn['blocks']) if b['rev'] > after]
    changed.sort(key=lambda x: (x[0], x[1], x[2] is not None))
    taken = changed[:limit]
    while len(taken) < len(changed) and changed[len(taken)][0] == taken[-1][0]:       # 同一行的不拆开
        taken.append(changed[len(taken)])
    replies = src.replies(turns[-20:]) if turns else {}
    heads = {}

    def head(n):
        if n not in heads:
            turn, _, cam = turns[n]
            heads[n] = src.header(turn, cam, latest=n == len(turns) - 1, reply_id=replies.get(turn['id']))
        return heads[n]

    blocks = [dict(_block(b, head(n)['state']), turn=turns[n][0]['id']) for _, n, b in taken if b is not None]
    used = sorted({n for _, n, _ in taken})
    return dict(blocks=blocks, turns=[head(n) for n in used], latest=head(len(turns) - 1) if turns else None,
                cursor=cursor_text(taken[-1][0]) if taken else cursor, more=len(changed) > len(taken))


def now_cursor(studio, conn, channel):
    """「从现在开始」的游标。"""
    return cursor_text(_newest_rev(Source(studio, conn, channel).collect(lambda found: bool(found))))


def detail(studio, conn, channel, turn_id, block_id, part, offset=0):
    """看全部：part = text | input | output | diff | steps（子任务里面的过程）。"""
    src = Source(studio, conn, channel)
    turns = src.collect(lambda found: turn_id in found)
    hit = next(((t, log) for t, log, _ in turns if t['id'] == turn_id), None)
    block = hit and hit[0]['by_id'].get(block_id)
    if not block:
        return None
    log = hit[1]
    offset = max(0, int(offset))
    if part == 'steps':
        ident = block.get('agent_id') or ''
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', ident):
            return None
        sub = log.path.with_suffix('') / 'subagents' / f'agent-{ident}.jsonl'
        if not sub.is_file():
            return None
        child = open_log(sub, log.provider, log.extra)
        steps = [_block(b, 'done') for t in child.turns for b in list(t['blocks'])]
        return dict(blocks=steps[offset:offset + MAX_BLOCKS], next=offset + MAX_BLOCKS if len(steps) > offset + MAX_BLOCKS else None)
    text = log.full(block, part)
    if text is None:
        return None
    return dict(text=text[offset:offset + DETAIL_PAGE], size=len(text),
                next=offset + DETAIL_PAGE if len(text) > offset + DETAIL_PAGE else None)


# ---------- 一条连接里订阅多个频道 ----------

MAX_WATCH = 24
_STREAMS = {}
_STREAMS_LOCK = threading.Lock()


class Watch:
    """一条 SSE 连接订阅的频道和各自的游标。订阅可以中途增减（开窗口、关窗口）。"""

    def __init__(self, ident):
        self.ident = ident
        self.lock = threading.Lock()
        self.channels = {}          # 频道 → 游标（'' = 从现在开始）
        self.heads = {}             # 频道 → 上次推过的最新一轮头
        self.dirty = False          # 订阅变过：要重发一次订阅清单

    def add(self, channel, cursor=''):
        channel = str(channel or '')
        if not re.fullmatch(r'[^\s|]{1,160}', channel):
            raise ValueError('频道名无效')
        if cursor:
            parse_cursor(cursor)
        with self.lock:
            if channel not in self.channels and len(self.channels) >= MAX_WATCH:
                raise ValueError(f'一条连接最多订阅 {MAX_WATCH} 个频道')
            self.channels[channel] = cursor
            self.heads.pop(channel, None)
            self.dirty = True

    def remove(self, channel):
        with self.lock:
            self.channels.pop(channel, None)
            self.heads.pop(channel, None)
            self.dirty = True

    def state(self):
        with self.lock:
            return dict(self.channels)

    def poll(self, studio, conn):
        """这一拍要推的事件 [(事件名, 数据)]。游标只在事件生成时前进。"""
        out = []
        if self.dirty:
            self.dirty = False
            for channel, cursor in self.state().items():
                if not cursor:
                    start = now_cursor(studio, conn, channel)
                    with self.lock:
                        if self.channels.get(channel) == '':
                            self.channels[channel] = start
            out.append(('watch', dict(channels=self.state())))
        for channel, cursor in self.state().items():
            if not cursor:
                continue
            try:
                delta = changes(studio, conn, channel, cursor)
            except Exception:                       # 一个频道的记录出问题，不连累同一连接里的其它窗口
                traceback.print_exc()
                continue
            latest = delta['latest']
            mark = json.dumps(latest, sort_keys=True, ensure_ascii=False) if latest else ''
            with self.lock:
                if self.channels.get(channel) != cursor:          # 这一拍里被退订或重订了
                    continue
                if not delta['blocks'] and not delta['turns'] and mark == self.heads.get(channel):
                    continue
                self.channels[channel] = delta['cursor']
                self.heads[channel] = mark
            turns = {t['id']: t for t in delta['turns']}
            if latest:
                turns[latest['id']] = latest
            out.append(('trace', dict(channel=channel, turns=list(turns.values()), blocks=delta['blocks'],
                                      cursor=delta['cursor'], more=delta['more'])))
        return out


def open_watch(ident):
    watch = Watch(ident)
    with _STREAMS_LOCK:
        _STREAMS[ident] = watch
    return watch


def close_watch(ident):
    with _STREAMS_LOCK:
        _STREAMS.pop(ident, None)


def get_watch(ident):
    with _STREAMS_LOCK:
        return _STREAMS.get(ident)
