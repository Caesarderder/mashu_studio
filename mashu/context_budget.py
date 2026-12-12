"""上下文预算（#52）：估算 token、按文件查人格 / 记忆 / 法典 / 守则的条数上限。

纯函数，不碰数据库，check.sh 可以直接跑：
    python3 mashu/context_budget.py [--root 仓库根] [--memory docs/memory]
只警告、不拦（退出码恒为 0）。按会话拆分系统提示的部分在 studio.py 的 `mashu context`。

token 估算规则（不调计数接口）：中日韩字符和全角标点每字算 1 token，其余字符每 4 个算 1 token（向上取整）。
实测 Claude 的分词对中文大约 1～1.3 token/字、英文和代码约 3.5～4 字符/token，所以这是偏保守的下限估计。
"""
import argparse
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import brain_memory as brainmem  # noqa: E402

# 默认预算；主配置 context_budget 里写同名键可以覆盖（mashu config 或 state/studio.json）
DEFAULT_BUDGET = dict(
    resident_tokens=8000,   # 每个角色常驻系统提示（估算 token）
    soul_lines=40,          # 项目子脑人格 soul.md 正文行数（不含 frontmatter 和空行）
    memory_items=80,        # 项目子脑 memory.md「已验证经验」条数
    codex_lines=120,        # 工程法典 .mashu/codex.md 总行数（空行也算）
    rules_items=50,         # 麻薯守则 docs/memory/守则.md 条数
)

CJK = re.compile('[⺀-鿿가-힯豈-﫿＀-￯　-〿]')
ITEM = re.compile(r'^(?:[-*+]|\d+[.、)])\s+\S')     # 只数顶格的条目，缩进的子项不算


def budget(override=None):
    out = dict(DEFAULT_BUDGET)
    for k, v in (override or {}).items() if isinstance(override, dict) else ():
        if k in out:
            try:
                out[k] = int(v)
            except (TypeError, ValueError):
                pass
    return out


def tokens(text):
    """估算 token：中日韩字符 1 字 1 token，其余 4 字符 1 token。"""
    text = text or ''
    cjk = len(CJK.findall(text))
    return cjk + math.ceil((len(text) - cjk) / 4)


def body(text):
    return brainmem.strip_frontmatter(text or '')


def content_lines(text):
    """正文非空行数（去掉 frontmatter）。"""
    return sum(1 for line in body(text).splitlines() if line.strip())


def all_lines(text):
    """总行数（和 wc -l 一样，空行也算）。"""
    return len((text or '').splitlines())


def list_items(text):
    """列表条目数（顶格 - / * / 1. 开头的行；缩进的子项不算）。"""
    return sum(1 for line in body(text).splitlines() if ITEM.match(line))


def memory_items(text):
    return len([x for x in brainmem.memory_items(text or '') if '（还没有' not in x])


def _read(path):
    try:
        return Path(path).read_text(errors='replace')
    except OSError:
        return None


# kind → (标签, 计数函数, 预算键, 单位, 超标时的处理建议)
CHECKS = {
    'soul': ('项目人格 soul.md', content_lines, 'soul_lines', '行', '一次性的事和细节移到 memory/<主题>.md，人格只留稳定的风格和偏好'),
    'memory': ('项目记忆 memory.md「已验证经验」', memory_items, 'memory_items', '条', '细节移到 memory/<主题>.md，旧条目移到 memory/archive.md'),
    'codex': ('工程法典 codex.md', all_lines, 'codex_lines', '行', '已结束的分工和旧的接口变更记录移到 codex-archive.md，只留在跑的'),
    'rules': ('麻薯守则 守则.md', list_items, 'rules_items', '条', '合并重复的条目，已经写进提示词模板或代码的删掉'),
}


def check_file(kind, path, limits):
    """一个文件的条数检查 → dict（文件不存在返回 None）。"""
    text = _read(path)
    if text is None:
        return None
    label, fn, key, unit, fix = CHECKS[kind]
    value, limit = fn(text), limits[key]
    over = value > limit
    return dict(kind=kind, label=label, path=str(path), value=value, limit=limit, unit=unit, over=over,
                chars=len(text), tokens=tokens(body(text)),
                reason=f'{label} {value} {unit}，超过上限 {limit} {unit}（{path}）：{fix}' if over else '')


def file_checks(root, memory_dir=None, limits=None):
    """一个工程的文件检查：子脑 soul / memory、法典；memory_dir 给了就再查麻薯守则。"""
    limits = limits or budget()
    p = brainmem.paths(root)
    items = [('soul', p['soul']), ('memory', p['memory']), ('codex', Path(root) / '.mashu' / 'codex.md')]
    if memory_dir:
        items.append(('rules', Path(memory_dir) / '守则.md'))
    return [x for x in (check_file(k, path, limits) for k, path in items) if x]


def static_resident(root, memory_dir, prompts_dir):
    """不看数据库的常驻提示估算（check.sh 用）：各角色由哪些文件拼成，按文件加总。
    不含当前并行功能名单、适配器附加段、变量替换后的长度差，所以比 `mashu context` 的数字略小。"""
    root, memory_dir, prompts_dir = Path(root), Path(memory_dir), Path(prompts_dir)
    docs = root / '.mashu'
    p = brainmem.paths(root)
    shared = [docs / 'rules.md', docs / 'codex.md']
    roles = {
        'crew': [prompts_dir / 'crew.md', prompts_dir / 'direct.md'] + shared,
        'producer': [prompts_dir / 'producer.md', memory_dir / '人格.md', docs / '子脑职责.md', memory_dir / '守则.md',
                     p['soul'], p['memory'], prompts_dir / 'brain.md'] + shared,
        'assistant': [prompts_dir / 'assistant.md', memory_dir / '人格.md', memory_dir / '守则.md', prompts_dir / 'brain.md'],
    }
    out = {}
    for role, files in roles.items():
        parts = []
        for f in files:
            text = _read(f)
            if text is not None:
                parts.append(dict(path=str(f), chars=len(text), tokens=tokens(body(text))))
        out[role] = dict(parts=parts, tokens=sum(x['tokens'] for x in parts), chars=sum(x['chars'] for x in parts))
    return out


def lint_text(root, memory_dir, prompts_dir, limits=None):
    """check.sh 的输出：(文字, 警告条数)。"""
    limits = limits or budget()
    lines, warns = [], 0
    for x in file_checks(root, memory_dir, limits):
        if x['over']:
            warns += 1
            lines.append(f'WARN 上下文预算：{x["reason"]}')
    for role, r in static_resident(root, memory_dir, prompts_dir).items():
        if r['tokens'] > limits['resident_tokens']:
            warns += 1
            top = sorted(r['parts'], key=lambda x: -x['tokens'])[:3]
            lines.append(f'WARN 上下文预算：{role} 常驻提示约 {r["tokens"]} token（按文件估算），超过 {limits["resident_tokens"]}；'
                         '最大的：' + '、'.join(f'{x["path"]} {x["tokens"]}' for x in top))
    head = f'上下文预算：{warns} 项超标（只警告，不拦；明细跑 mashu context）' if warns else '上下文预算：未超标'
    return '\n'.join([head] + lines), warns


def main(argv=None):
    ap = argparse.ArgumentParser(description='上下文预算检查（只警告）')
    ap.add_argument('--root', default='.')
    ap.add_argument('--memory', help='麻薯记忆目录，默认 <root>/docs/memory')
    ap.add_argument('--prompts', help='提示词模板目录，默认 <root>/mashu/prompts')
    a = ap.parse_args(argv)
    root = Path(a.root)
    text, _ = lint_text(root, a.memory or root / 'docs' / 'memory', a.prompts or root / 'mashu' / 'prompts')
    print(text)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
