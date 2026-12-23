"""事项类型：一个 JSONC 文件定义字段、展示区块、可调用方法和提示词。新增类型只加文件，不改代码。

查找顺序：<运行数据>/item-types/*.jsonc（机主自己加的，同名覆盖内置） > mashu/items/types/*.jsonc。
每次读取都看文件修改时间，改完定义不用重启。
"""
import json
import re
from pathlib import Path

from . import host

BUILTIN = Path(__file__).resolve().parent / 'types'
TYPE_ID = re.compile(r'^[a-z][a-z0-9_.-]{0,40}$')
FIELD_NAME = re.compile(r'^[A-Za-z][A-Za-z0-9_]{0,40}$')
SCALARS = ('string', 'integer', 'number', 'boolean')
BLOCK_KINDS = ('text', 'facts', 'checklist', 'gallery', 'link', 'table', 'diagram', 'question')
HANDLERS = ('patch', 'append', 'check', 'set')
LAYOUTS = ('media', 'track', 'choice', 'report', 'line')      # 网页首页那一行怎么排
DEFAULT_TYPE = 'task'


class TypeError_(ValueError):
    pass


def jsonc(text):
    """去掉注释和多余的尾逗号再按 JSON 解析（字符串里的 // 不动）。"""
    no_comments = re.sub(r'"(?:[^"\\]|\\.)*"|/\*.*?\*/|//[^\r\n]*',
                         lambda m: m.group(0) if m.group(0).startswith('"') else ' ', text, flags=re.S)
    cleaned = re.sub(r'"(?:[^"\\]|\\.)*"|,(\s*[}\]])',
                     lambda m: m.group(0) if m.group(0).startswith('"') else m.group(1), no_comments)
    return json.loads(cleaned)


def dirs():
    out = [BUILTIN]
    if host.studio is not None:
        out.append(Path(host.studio.HOME) / 'item-types')
    return out


_cache = {}


def _read(path):
    st = path.stat()
    sig = (st.st_mtime_ns, st.st_size)
    hit = _cache.get(str(path))
    if hit and hit[0] == sig:
        return hit[1], hit[2]
    try:
        definition = jsonc(path.read_text(encoding='utf-8'))
        problems = check_definition(definition)
    except (ValueError, OSError, AttributeError, KeyError, TypeError) as exc:
        definition, problems = None, [f'读不了：{exc}']
    _cache[str(path)] = (sig, definition, problems)
    return definition, problems


def load():
    """(可用类型 {id: 定义}, 有问题的文件 [(路径, [问题])])。后面的目录覆盖前面的。"""
    good, bad = {}, []
    for d in dirs():
        if not d.is_dir():
            continue
        for p in sorted(d.glob('*.jsonc')):
            definition, problems = _read(p)
            if problems:
                bad.append((str(p), problems))
                continue
            good[definition['type']] = definition
    return good, bad


def get(type_id):
    types, bad = load()
    if type_id in types:
        return types[type_id]
    hint = '；'.join(f'{Path(p).name}：{x[0]}' for p, x in bad) if bad else ''
    raise TypeError_(f'没有事项类型 {type_id}（可选 {", ".join(sorted(types))}）' + (f'。有问题的定义文件：{hint}' if hint else ''))


def fallback(type_id):
    """类型文件被删 / 改坏时，老事项仍能展示。"""
    types, _ = load()
    return types.get(type_id) or dict(type=type_id, label=type_id, fields={}, blocks=[], methods={}, prompts={})


def _check_schema(schema, path, problems):
    if not isinstance(schema, dict):
        problems.append(f'{path} 要是对象')
        return
    kind = schema.get('type')
    if kind == 'array':
        _check_schema(schema.get('items'), path + '[]', problems)
    elif kind == 'object':
        for name, child in (schema.get('properties') or {}).items():
            if not FIELD_NAME.match(name):
                problems.append(f'{path}.{name} 字段名不合法')
            _check_schema(child, f'{path}.{name}', problems)
    elif kind not in SCALARS:
        problems.append(f'{path}.type 只能是 {"/".join(SCALARS)}/array/object')


def check_definition(d):
    problems = []
    if not isinstance(d, dict):
        return ['定义要是一个对象']
    if not TYPE_ID.match(str(d.get('type') or '')):
        problems.append('type 要是小写字母开头的短标识，例如 game.feature')
    if not str(d.get('label') or '').strip():
        problems.append('缺 label（给人看的类型名）')
    if len(str(d.get('mark') or '')) > 1:
        problems.append('mark 只能是一个字')
    if d.get('layout') not in (None, *LAYOUTS):
        problems.append(f'layout 只能是 {"/".join(LAYOUTS)}')
    fields = d.get('fields', {})
    if not isinstance(fields, dict):
        return problems + ['fields 要是对象']
    for name, schema in fields.items():
        if not FIELD_NAME.match(name):
            problems.append(f'fields.{name} 字段名不合法')
        _check_schema(schema, f'fields.{name}', problems)
    for name in d.get('required', []):
        if name not in fields:
            problems.append(f'required 里的 {name} 没有定义')
    for i, b in enumerate(d.get('blocks', [])):
        if not isinstance(b, dict) or b.get('kind') not in BLOCK_KINDS:
            problems.append(f'blocks[{i}].kind 只能是 {"/".join(BLOCK_KINDS)}')
            continue
        used = list(b.get('fields') or []) + ([b['field']] if b.get('field') else [])
        for name in used:
            if name not in fields:
                problems.append(f'blocks[{i}] 引用了没定义的字段 {name}')
        if b['kind'] not in ('gallery', 'question') and not used:
            problems.append(f'blocks[{i}]（{b["kind"]}）要指定 field 或 fields')
    if d.get('progress') and d['progress'] not in fields:
        problems.append('progress 指的字段没定义')
    for name, m in (d.get('methods') or {}).items():
        if not isinstance(m, dict) or m.get('handler') not in HANDLERS:
            problems.append(f'methods.{name}.handler 只能是 {"/".join(HANDLERS)}')
            continue
        used = list(m.get('fields') or []) + ([m['field']] if m.get('field') else [])
        if not used:
            problems.append(f'methods.{name} 要指定 field 或 fields')
        for f in used:
            if f not in fields:
                problems.append(f'methods.{name} 引用了没定义的字段 {f}')
        if m['handler'] in ('append', 'check') and (fields.get(m.get('field')) or {}).get('type') != 'array':
            problems.append(f'methods.{name} 的 field 要是数组')
        if m.get('audience') not in (None, 'owner'):
            problems.append(f'methods.{name}.audience 只能省略或写 owner')
    for name, text in (d.get('prompts') or {}).items():
        if not isinstance(text, str) or not text.strip():
            problems.append(f'prompts.{name} 要是非空文字')
    return problems


def check_value(schema, value, path='值'):
    kind = schema.get('type')
    ok = {'string': lambda v: isinstance(v, str), 'integer': lambda v: isinstance(v, int) and not isinstance(v, bool),
          'number': lambda v: isinstance(v, (int, float)) and not isinstance(v, bool), 'boolean': lambda v: isinstance(v, bool),
          'array': lambda v: isinstance(v, list), 'object': lambda v: isinstance(v, dict)}[kind]
    if not ok(value):
        raise TypeError_(f'{path} 应该是 {kind}')
    if 'enum' in schema and value not in schema['enum']:
        raise TypeError_(f'{path} 只能是 {" / ".join(map(str, schema["enum"]))}')
    if kind == 'string' and len(value) > schema.get('maxLength', 20000):
        raise TypeError_(f'{path} 最多 {schema.get("maxLength", 20000)} 个字')
    if kind == 'array':
        if len(value) > schema.get('maxItems', 500):
            raise TypeError_(f'{path} 最多 {schema.get("maxItems", 500)} 项')
        for i, x in enumerate(value):
            check_value(schema['items'], x, f'{path}[{i}]')
    if kind == 'object':
        props = schema.get('properties') or {}
        for name in schema.get('required', []):
            if name not in value:
                raise TypeError_(f'{path} 缺 {name}')
        for name, x in value.items():
            if name in props:
                check_value(props[name], x, f'{path}.{name}')
            elif schema.get('additionalProperties') is not True:
                raise TypeError_(f'{path} 不认识字段 {name}')


def check_fields(definition, fields, *, require=False):
    """校验事项字段。require=True 时必填项也要齐（新建时）。"""
    if not isinstance(fields, dict):
        raise TypeError_('字段要是对象')
    spec = definition.get('fields', {})
    for name, value in fields.items():
        if name not in spec:
            raise TypeError_(f'类型 {definition["type"]} 没有字段 {name}（可选 {", ".join(spec) or "无"}）')
        check_value(spec[name], value, name)
    if require:
        missing = [n for n in definition.get('required', []) if fields.get(n) in (None, '', [])]
        if missing:
            raise TypeError_(f'类型 {definition["type"]} 还缺必填字段：{", ".join(missing)}')


def apply_method(definition, fields, name, data, *, owner):
    """执行类型自定义方法，返回新的字段字典。"""
    m = (definition.get('methods') or {}).get(name)
    if not m:
        raise TypeError_(f'类型 {definition["type"]} 没有方法 {name}（可选 {", ".join(definition.get("methods") or {}) or "无"}）')
    if m.get('audience') == 'owner' and not owner:
        raise TypeError_(f'方法 {name} 只有机主能调用')
    if not isinstance(data, dict):
        raise TypeError_('方法参数要是对象')
    out = dict(fields)
    handler = m['handler']
    if handler == 'patch':
        extra = set(data) - set(m['fields'])
        if extra or not data:
            raise TypeError_(f'方法 {name} 只改这些字段：{", ".join(m["fields"])}')
        out.update(data)
    elif handler == 'set':
        if 'value' not in data:
            raise TypeError_(f'方法 {name} 需要 value')
        out[m['field']] = data['value']
    elif handler == 'append':
        if 'item' not in data:
            raise TypeError_(f'方法 {name} 需要 item')
        out[m['field']] = list(out.get(m['field']) or []) + [data['item']]
    elif handler == 'check':
        seq = [dict(x) if isinstance(x, dict) else dict(text=str(x)) for x in out.get(m['field']) or []]
        i = data.get('index')
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(seq):
            raise TypeError_(f'方法 {name} 需要 index（0–{len(seq) - 1}）')
        seq[i]['done'] = bool(data.get('done', True))
        out[m['field']] = seq
    check_fields(definition, out)
    return out


def progress(definition, fields):
    name = definition.get('progress')
    seq = fields.get(name) if name else None
    if not seq:
        return None
    return dict(done=sum(1 for x in seq if isinstance(x, dict) and x.get('done')), total=len(seq))


def _label(definition, name):
    return (definition.get('fields', {}).get(name) or {}).get('title') or name


def _show(value):
    if isinstance(value, bool):
        return '是' if value else '否'
    if isinstance(value, list):
        return '、'.join(_show(x) for x in value)
    if isinstance(value, dict):
        return '；'.join(f'{k}={_show(v)}' for k, v in value.items())
    return str(value)


def blocks(definition, fields, assets):
    """把字段按类型定义渲染成网页区块；没数据的区块不出现。"""
    out = []
    for b in definition.get('blocks', []):
        kind, title = b['kind'], b.get('title') or ''
        value = fields.get(b.get('field')) if b.get('field') else None
        block = None
        if kind == 'text' and value:
            block = dict(text=str(value))
        elif kind == 'facts':
            data = [dict(label=_label(definition, n), value=_show(fields[n])) for n in b.get('fields', [b.get('field')])
                    if n and fields.get(n) not in (None, '', [])]
            block = dict(rows=data) if data else None
        elif kind == 'checklist' and value:
            block = dict(items=[dict(text=x.get('text', ''), done=bool(x.get('done'))) if isinstance(x, dict)
                                else dict(text=str(x), done=False) for x in value])
        elif kind == 'gallery':
            ids = [a['id'] for a in assets if a['mime'].startswith(('image/', 'video/'))]
            block = dict(assets=ids) if ids else None
        elif kind == 'link':
            links = []
            for n in b.get('fields') or [b.get('field')]:
                v = fields.get(n)
                for x in (v if isinstance(v, list) else [v]):
                    if isinstance(x, dict) and x.get('url'):
                        links.append(dict(label=x.get('label') or x['url'], url=x['url']))
                    elif isinstance(x, str) and x:
                        links.append(dict(label=_label(definition, n), url=x))
            links += [dict(label=a['name'], url=a['url']) for a in assets if a['url']]
            block = dict(links=links) if links else None
        elif kind == 'table' and value:
            if isinstance(value, dict):
                block = dict(columns=value.get('columns') or [], rows=value.get('rows') or [])
            else:
                columns = b.get('columns') or list(value[0])
                block = dict(columns=columns, rows=[[_show(r.get(c, '')) for c in columns] for r in value])
        elif kind == 'diagram' and value:
            block = dict(mermaid=str(value))
        if block:
            out.append(dict(kind=kind, title=title, **block))
    # 链接附件即使类型没声明 link 区块也要看得到
    if not any(b['kind'] == 'link' for b in out):
        links = [dict(label=a['name'], url=a['url']) for a in assets if a['url']]
        if links:
            out.append(dict(kind='link', title='链接', links=links))
    if not any(b['kind'] == 'gallery' for b in out):
        ids = [a['id'] for a in assets if a['mime'].startswith(('image/', 'video/'))]
        if ids:
            out.append(dict(kind='gallery', title='画面', assets=ids))
    return out
