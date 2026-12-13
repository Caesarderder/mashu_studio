"""caesar-docs distribution and drift detection."""

import difflib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time


NAME = 'caesar-docs'
_CODE = Path(__file__).resolve().parents[1]


def content_root(code, env=os.environ):
    """线上跑 state/runtime 快照时，技能来源仍取工作区那份（和守则、文档一样即时生效；全局软链接也指向工作区）。"""
    if env.get('MASHU_CONTENT'):
        return Path(env['MASHU_CONTENT'])
    code = Path(code)
    if code.name == 'runtime' and code.parent.name == 'state' and (code.parent.parent / '.git').exists():
        return code.parent.parent
    return code


_ROOT = content_root(_CODE)
SOURCE = _ROOT / 'skills' / NAME
SUBMODULE = '子模块（随上游）'
WORKTREE = '工作树（随分支）'
TRACKED = '仓库跟踪（项目自管）'
PINNED = (SUBMODULE, WORKTREE, TRACKED)
LEGACY = {'SKILL.md': '54f6b347ddafaaf4e4b04d79e08dea7f666034c205fbc44a52cbdffab9fde17e'}
IGNORED = {'.ruff_cache', '__pycache__', '.DS_Store'}
PRUNE = {'.git', '.agents', '.mashu', 'state', 'node_modules', '.venv', '.build', 'Library', 'DerivedData'}
REPORT = _ROOT / '.mashu' / 'drift-report.md'     # docs-sync --fix 写出：本地改过的条目（未覆盖），交对应项目子脑处理（#194）
SELF_MANAGED = ('zeus',)                           # 默认自管项目：它们的 caesar-docs 副本由项目自己维护，--fix 不动（可用配置 skills_self_managed 改）


def walk(root):
    for directory, dirs, _ in os.walk(root):
        dirs[:] = sorted(name for name in dirs if name not in PRUNE and not name.startswith('.'))
        yield Path(directory)


def lock_path(root):
    return root / '.agents' / 'skills-lock.json'


def nested_checkout(root, directory):
    """directory 在 root 下的 git 子模块或工作树里（根目录的 .git 是文件）：内容跟着上游提交 / 自己的分支走，不由 sync 覆盖。
    返回 SUBMODULE / WORKTREE / None。"""
    while directory != root and root in directory.parents:
        git = directory / '.git'
        if git.is_file():
            try:
                pointer = git.read_text(errors='replace')
            except OSError:
                pointer = ''
            return WORKTREE if '/worktrees/' in pointer else SUBMODULE
        directory = directory.parent
    return None


def git_tracked(directory):
    """directory 下的 .agents/skills/caesar-docs 被所在 git 仓库跟踪：副本随那个仓库的提交走，覆盖会弄脏 clone（xnergy #545）。"""
    try:
        out = subprocess.run(['git', '-C', str(directory), 'ls-files', '--', f'.agents/skills/{NAME}'],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0 and bool(out.stdout.strip())


def project_paths(projects, include_submodules=False):
    seen = set()
    for project in projects:
        root = Path(project['path']).resolve()
        for directory in walk(root):
            target = directory / '.agents' / 'skills' / NAME
            if directory not in seen and (lock_path(directory).is_file() or target.exists() or target.is_symlink()):
                seen.add(directory)
                pinned = nested_checkout(root, directory)
                if not pinned and not lock_path(directory).is_file() and git_tracked(directory):
                    pinned = TRACKED          # 没有麻薯锁文件、又被仓库跟踪：项目自管，不同步不报漂移
                if include_submodules or not pinned:
                    yield project['id'], directory, target, pinned


def digest(root):
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(root.rglob('*')) if path.is_file()
            and not IGNORED.intersection(path.relative_to(root).parts) and path.suffix != '.pyc'}


def fingerprint(files):
    return hashlib.sha256(''.join(files[name] for name in sorted(files)).encode()).hexdigest() if files else None


def version(root):
    path = root / 'VERSION'
    return path.read_text().strip() if path.is_file() else None


def load_lock(root):
    path = lock_path(root)
    if not path.exists():
        return {'version': 1, 'skills': {}}
    lock = json.loads(path.read_text())
    entries = lock.get('skills') if isinstance(lock, dict) else None
    if not isinstance(entries, dict):
        raise ValueError(f'无效的 skills-lock.json：{path}')
    entry = entries.get(NAME, {})
    if not isinstance(entry, dict) or ('files' in entry and not isinstance(entry['files'], dict)):
        raise ValueError(f'无效的 caesar-docs 锁记录：{path}')
    return lock


def atomic_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix='.mashu-') as tmp:
        ready = Path(tmp) / path.name
        ready.write_text(text)
        os.replace(ready, path)


def link_skill(target, source=SOURCE, backup=None):
    if target.is_symlink() and target.resolve() == source.resolve():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix='.mashu-skill-') as tmp:
        ready = Path(tmp) / NAME
        ready.symlink_to(source.resolve())
        if not target.exists() and not target.is_symlink():
            os.replace(ready, target)
            return
        if backup is None:
            raise ValueError(f'现有安装需先备份：{target}')
        backup.mkdir(parents=True, exist_ok=True)
        saved = Path(tempfile.mkdtemp(dir=backup, prefix='caesar-docs-')) / NAME
        shutil.move(str(target), str(saved))
        try:
            os.replace(ready, target)
        except OSError:
            shutil.move(str(saved), str(target))
            raise
        return saved


def claude_plugin(home, source=SOURCE):
    plugin = home / 'claude-plugins' / NAME
    manifest = plugin / '.claude-plugin' / 'plugin.json'
    text = json.dumps({'name': NAME, 'version': version(source), 'description': 'Caesar knowledge map'}, indent=2) + '\n'
    if not manifest.exists() or manifest.read_text() != text:
        atomic_text(manifest, text)
    link_skill(plugin / 'skills' / NAME, source, home / 'backup')
    return plugin


def status_row(target, wanted, source, root=None, project=None):
    current = digest(target)
    expected = None
    if root is not None:
        expected = load_lock(root).get('skills', {}).get(NAME, {}).get('files')
        expected = ({path: sha for path, sha in expected.items() if not IGNORED.intersection(Path(path).parts)
                     and Path(path).suffix != '.pyc'} if expected is not None else None)
    if not current:
        status = '缺失'
    elif current == wanted:
        status = '一致'
    elif current == expected or current == LEGACY:
        status = '落后'
    else:
        status = '本地改过'
    linked = target.is_symlink() and target.resolve() == source.resolve()
    return dict(path=str(target), project=project, version=version(target), fingerprint=fingerprint(current),
                status=status, linked=linked)


def diff_label(target):
    return str(target).strip('/').replace('/', '__')[-180:]


def changed_files(source, target):
    local, ref = digest(target), digest(source)
    return [rel for rel in sorted(set(local) | set(ref)) if local.get(rel) != ref.get(rel)]


def unified_diff(source, target):
    """来源 → 本地副本的统一 diff（文本文件）；只有二进制或仅元数据不同时给一句说明。"""
    lines = []
    for rel in changed_files(source, target):
        a = (source / rel).read_text(errors='replace').splitlines(keepends=True) if (source / rel).is_file() else []
        b = (target / rel).read_text(errors='replace').splitlines(keepends=True) if (target / rel).is_file() else []
        lines.extend(difflib.unified_diff(a, b, fromfile=f'来源/{rel}', tofile=f'本地/{rel}'))
    return ''.join(lines) or '（只有二进制文件或仅元数据不同）\n'


def save_drift(home, target, source, stamp):
    """本地改过的副本覆盖前：把它和来源的统一 diff 与整份副本存进 home/skill-host/merge-back/<时间>/，由主脑核对后再合回来源（#180）。返回 diff 文件路径。"""
    label = diff_label(target)
    out = home / 'skill-host' / 'merge-back' / stamp
    out.mkdir(parents=True, exist_ok=True)
    diff = out / f'{label}.diff'
    atomic_text(diff, unified_diff(source, target))
    shutil.copytree(target, out / 'copy' / label, symlinks=True, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(*IGNORED, '*.pyc'))
    return diff


def sync_copy(root, target, source, wanted, apply, home=None, stamp=None):
    """工程副本同步：返回空（无需改）或本次动作的标签。本地改过的先存 diff 与副本（#180），再覆盖。"""
    row = status_row(target, wanted, source, root)
    if (target.is_symlink() or target.exists() and not target.is_dir() or root not in target.parent.resolve().parents):
        raise ValueError(f'工程副本需人工复核，未覆盖：{target}')
    lock = load_lock(root)
    entry = dict(category='docs', index='docs/indexes/docs.md', version=version(source),
                 source='mashu_studio/skills/caesar-docs', files=wanted)
    entries = lock.setdefault('skills', {})
    prior = entries.get(NAME, {})
    if row['status'] == '一致' and prior.get('files') == wanted:
        return None
    label = {'缺失': '补副本', '落后': '更新副本', '本地改过': '本地改过·已存 diff 后覆盖', '一致': '更新登记'}.get(row['status'], '更新副本')
    if not apply:
        return label
    if row['status'] == '本地改过' and home is not None:
        save_drift(home, target, source, stamp or time.strftime('%Y%m%d-%H%M%S'))
    if row['status'] != '一致':
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix='.mashu-skill-') as tmp:
            ready, previous = Path(tmp) / NAME, Path(tmp) / 'previous'
            shutil.copytree(source, ready, ignore=shutil.ignore_patterns(*IGNORED, '*.pyc'))
            if target.exists():
                target.rename(previous)
            try:
                ready.rename(target)
                entries[NAME] = entry
                atomic_text(lock_path(root), json.dumps(lock, ensure_ascii=False, indent=2) + '\n')
            except OSError:
                if target.exists():
                    target.rename(ready)
                if previous.exists():
                    previous.rename(target)
                raise
    else:
        entries[NAME] = entry
        atomic_text(lock_path(root), json.dumps(lock, ensure_ascii=False, indent=2) + '\n')
    return label


def installations(home, user_home, codex_homes):
    opencode = Path(os.environ.get('XDG_CONFIG_HOME') or user_home / '.config') / 'opencode'
    return [user_home / '.claude' / 'skills' / NAME, user_home / '.codex' / 'skills' / NAME,
            user_home / '.gemini' / 'skills' / NAME, opencode / 'skills' / NAME,
            home / 'skill-host' / '.claude' / 'skills' / NAME,
            home / 'claude-plugins' / NAME / 'skills' / NAME, home / 'opencode-config' / 'skills' / NAME,
            *(path / 'skills' / NAME for path in codex_homes)]


def inventory(home, user_home, codex_homes, projects, source=SOURCE):
    wanted = digest(source)
    rows = [dict(path=str(source), project=None, version=version(source), fingerprint=fingerprint(wanted), status='来源', linked=False)]
    targets = [(None, None, path, None) for path in installations(home, user_home, codex_homes)]
    for project, root, target, pinned in [*targets, *project_paths(projects, include_submodules=True)]:
        try:
            if pinned:
                rows.append({**status_row(target, wanted, source, None, project), 'status': pinned})
                continue
            rows.append(status_row(target, wanted, source, root, project))
        except (OSError, ValueError, TypeError) as exc:
            rows.append(dict(path=str(target), project=project, version=None, fingerprint=None,
                             status='无法读取', linked=False, error=str(exc)))
    return rows


def sync(home, user_home, codex_homes, projects, *, apply=False, managed_only=False, project=None, source=SOURCE):
    wanted = digest(source)
    if 'SKILL.md' not in wanted or 'VERSION' not in wanted:
        raise ValueError(f'缺少 caesar-docs 来源：{source}')
    if apply:
        home.mkdir(parents=True, exist_ok=True)
        with (home / '.caesar-docs-sync.lock').open('a') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            return sync_targets(home, user_home, codex_homes, projects, source, wanted, apply, managed_only, project)
    return sync_targets(home, user_home, codex_homes, projects, source, wanted, apply, managed_only, project)


def sync_targets(home, user_home, codex_homes, projects, source, wanted, apply, managed_only, project_filter):
    """漂移同步（#180）分三类：缺失 → 补软链；该是软链却是副本 → 改软链（本地改过的先存 diff，再覆盖，原件进备份）；
    软链指向别处 → 重指软链。工程副本按锁文件同步，本地改过的同样先存 diff 再覆盖。只预览时不写任何文件。"""
    changes, errors = [], []
    stamp = time.strftime('%Y%m%d-%H%M%S')
    paths = installations(home, user_home, codex_homes)
    for target in paths[4:] if managed_only else paths:
        try:
            if target.is_symlink() and target.resolve() == source.resolve():
                continue
            if not target.exists() and not target.is_symlink():
                label, drift = '补软链', False
            elif target.is_symlink():
                label, drift = '重指软链', False
            else:
                drift = digest(target) != wanted
                label = '改软链' + ('·本地改过，已存 diff' if drift else '')
            saved_diff = save_drift(home, target, source, stamp) if apply and drift else None
            saved = link_skill(target, source, home / 'backup') if apply else None
            extra = [f'原件备份 {saved}'] if saved else []
            if saved_diff:
                extra.append(f'diff {saved_diff}')
            changes.append(f'[{label}] {target}' + (f'（{"；".join(extra)}）' if extra else ''))
        except (ValueError, OSError) as exc:
            errors.append(f'{target}：{exc}')
    if apply:
        claude_plugin(home, source)
    for project, root, target, _ in project_paths(projects):
        if project_filter and project != project_filter:
            continue
        try:
            label = sync_copy(root, target, source, wanted, apply, home=home, stamp=stamp)
            if label:
                changes.append(f'[{label}] {target}')
        except (ValueError, OSError, TypeError) as exc:
            errors.append(f'{target}：{exc}')
    return changes, errors


def self_managed(target, projects, names, project=None):
    """project 在自管名单里，或 target 实际落在名单里某个工程的目录下（软链接解析后看）：--fix 不动。"""
    names = set(names or ())
    if not names:
        return False
    if project in names:
        return True
    try:
        resolved = Path(target).resolve()
    except OSError:
        return False
    for item in projects:
        if item['id'] in names:
            root = Path(item['path']).resolve()
            if resolved == root or root in resolved.parents:
                return True
    return False


def relink(target, source, backup):
    """target 是软链接（断开的，或指向内容与来源一致的别处）：旧链接的去向记成文本存进备份，再原子地改指向来源。返回备份记录路径。"""
    backup.mkdir(parents=True, exist_ok=True)
    record = backup / f'{diff_label(target)}.link'
    atomic_text(record, f'{target} -> {os.readlink(target)}\n')
    with tempfile.TemporaryDirectory(dir=target.parent, prefix='.mashu-skill-') as tmp:
        ready = Path(tmp) / NAME
        ready.symlink_to(source.resolve())
        os.replace(ready, target)
    return record


def diff_stats(text):
    lines = text.splitlines()
    return (sum(1 for line in lines if line.startswith('+') and not line.startswith('+++')),
            sum(1 for line in lines if line.startswith('-') and not line.startswith('---')))


def fix(home, user_home, codex_homes, projects, *, apply=False, self_managed_ids=SELF_MANAGED, source=SOURCE,
        report=REPORT, stamp=None):
    """docs-sync --fix（#194）。逐个安装位置分类处理，能自动修的直接修，本地改过的只出报告：
    - 缺失：用户级补软链；工程副本按锁文件补齐（副本不改成软链，免得工程仓库里出现指向本机的链接）。
    - 该是软链却是副本、内容与来源一致：原件先备份到 home/backup/caesar-docs/<时间>/，再改软链。
    - 软链断开，或指向内容与来源一致的别处：旧链接记入备份，再改指向来源。
    - 工程副本落后（没有本地改动）：按锁文件更新。
    - 本地改过：不覆盖，对来源生成 diff（home/drift-diffs/）并写入报告 report。
    - 工作树 / 子模块、自管名单（self_managed_ids，默认 zeus）：不动。
    单条出错不中断其他条目，结果里汇总 errors。apply=False 只预览，不写任何文件（备份、diff、报告都不写）。"""
    wanted = digest(source)
    if 'SKILL.md' not in wanted or 'VERSION' not in wanted:
        raise ValueError(f'缺少 caesar-docs 来源：{source}')
    stamp = stamp or time.strftime('%Y%m%d-%H%M%S')
    ctx = dict(home=home, source=source, wanted=wanted, apply=apply, stamp=stamp, projects=projects,
               managed=self_managed_ids, backup=home / 'backup' / NAME / stamp,
               result=dict(applied=apply, fixed=[], drift=[], skipped=[], errors=[], report=None))
    if apply:
        home.mkdir(parents=True, exist_ok=True)
        with (home / '.caesar-docs-sync.lock').open('a') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            _fix_all(ctx, user_home, codex_homes)
    else:
        _fix_all(ctx, user_home, codex_homes)
    result = ctx['result']
    if apply and report is not None:
        atomic_text(Path(report), render_report(result, source, time.strftime('%Y-%m-%d %H:%M:%S')))
        result['report'] = str(report)
    return result


def _fix_all(ctx, user_home, codex_homes):
    entries = [(None, None, target, None) for target in installations(ctx['home'], user_home, codex_homes)]
    entries += list(project_paths(ctx['projects'], include_submodules=True))
    for project, root, target, pinned in entries:
        try:
            _fix_one(ctx, project, root, target, pinned)
        except (ValueError, OSError, TypeError) as exc:
            ctx['result']['errors'].append(f'{target}：{exc}')


def _fix_one(ctx, project, root, target, pinned):
    res, source, wanted, apply = ctx['result'], ctx['source'], ctx['wanted'], ctx['apply']
    if pinned:
        res['skipped'].append(f'[{pinned}，不动] {target}')
        return
    if self_managed(target, ctx['projects'], ctx['managed'], project):
        res['skipped'].append(f'[项目自管，不动] {target}')
        return
    if target.is_symlink() and target.resolve() == source.resolve():
        return
    if root is not None:
        if status_row(target, wanted, source, root, project)['status'] == '本地改过':
            return _drift(ctx, project, target)
        label = sync_copy(root, target, source, wanted, apply, home=ctx['home'], stamp=ctx['stamp'])
        if label:
            res['fixed'].append(f'[{label}] {target}')
        return
    if not target.exists() and not target.is_symlink():
        label, act = '补软链', lambda: link_skill(target, source)
    elif target.is_symlink():
        if target.exists() and digest(target) != wanted:
            return _drift(ctx, project, target)
        label, act = '重指软链', lambda: relink(target, source, ctx['backup'])
    elif target.is_dir() and digest(target) == wanted:
        label, act = '改软链', lambda: link_skill(target, source, ctx['backup'])
    else:
        return _drift(ctx, project, target)
    saved = act() if apply else None
    res['fixed'].append(f'[{label}] {target}' + (f'（原件备份 {saved}）' if saved else ''))


def _drift(ctx, project, target):
    """本地改过：不覆盖。记下改动摘要；--fix 时把完整 diff 写到 home/drift-diffs/。"""
    text = unified_diff(ctx['source'], target)
    diff = None
    if ctx['apply']:
        diff = ctx['home'] / 'drift-diffs' / f'{diff_label(target)}.diff'
        atomic_text(diff, text)
    add, dele = diff_stats(text)
    files = changed_files(ctx['source'], target)
    ctx['result']['drift'].append(dict(path=str(target), project=project or '用户级', files=files, add=add, dele=dele,
                                       diff=str(diff) if diff else None))


def render_report(result, source, when):
    """报告（.mashu/drift-report.md）：本地改过的条目逐条列 diff 路径和建议，交对应项目子脑处理；其余按类列出，便于核对。"""
    out = ['# caesar-docs 漂移报告', '', f'生成于 {when}；来源 {source}（版本 {version(source) or "未知"}）。', '',
           f'本次 `mashu docs-sync --fix`：已处理 {len(result["fixed"])} 处，本地改过 {len(result["drift"])} 处（未覆盖），'
           f'跳过 {len(result["skipped"])} 处，出错 {len(result["errors"])} 处。', '',
           '## 本地改过（未覆盖，请对应项目子脑处理）', '',
           '本地版本没有被覆盖。核对下面的 diff：默认建议「保留本地版并上交来源」（把有用的改动合进 caesar-docs 来源）；'
           '确认来源应当覆盖时再手动处理。', '']
    for item in result['drift']:
        names = '、'.join(item['files'][:5]) + ('…' if len(item['files']) > 5 else '')
        out += [f'- `{item["path"]}`', f'  - 所属项目：{item["project"]}',
                f'  - 改动：{len(item["files"])} 个文件不同（{names or "无"}），+{item["add"]} −{item["dele"]} 行',
                f'  - 完整 diff：{item["diff"] or "（预览时不生成，--fix 后出现）"}', '  - 建议：保留本地版并上交来源']
    if not result['drift']:
        out.append('（无）')
    for title, key in (('已处理（本次）', 'fixed'), ('跳过（工作树、子模块、项目自管，不动）', 'skipped'), ('出错', 'errors')):
        out += ['', f'## {title}', *(f'- {line}' for line in result[key]), *([] if result[key] else ['（无）'])]
    return '\n'.join(out) + '\n'
