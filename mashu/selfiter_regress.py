"""回归场景（#55）：tests/regressions/<场景>/scene.json，每个真实事故或复发问题沉淀成一个可重放的场景。

scene.json：{"id", "title", "incident"（哪天什么事）, "fixed_in"（哪个功能 / 提交修的）,
             "tests": ["test_xxx.Class.method", ...]（在 tests/ 下按 unittest 路径跑，假 claude、独立 tmux，不花钱）,
             "replay": "replay.py"（可选，场景目录里自带的重放脚本，当 unittest 模块跑）}
同一场景连跑 N 次（默认 3，pass^3）都通过才算通过：只通过一次不算，间歇性失败本身就是问题。
CLI：mashu self-iterate regress [场景…] [--times 3]。日报验效时看这一组场景，通过情况写进素材。
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import studio
from studio import cfg

SCENE_TIMEOUT = 300


def root_dir():
    return Path(studio.CONTENT)


def scenes_dir(root=None):
    return Path(root or root_dir()) / 'tests' / 'regressions'


def load_scenes(root=None):
    out = []
    d = scenes_dir(root)
    if not d.is_dir():
        return out
    for p in sorted(d.glob('*/scene.json')):
        try:
            s = json.loads(p.read_text())
        except ValueError:
            continue
        if isinstance(s, dict) and s.get('id'):
            s['dir'] = str(p.parent)
            out.append(s)
    return out


def run_scene(scene, times=3, root=None):
    """scene：场景字典，或场景目录。→ dict(id, runs, passed, ok, secs, out)。ok = 每次都通过。"""
    root = Path(root or root_dir())
    if not isinstance(scene, dict):
        p = Path(scene)
        scene = json.loads((p / 'scene.json').read_text())
        scene['dir'] = str(p)
    tests_dir = root / 'tests'
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(root / 'mashu'), str(tests_dir), scene['dir']]))
    for k in [k for k in env if k.startswith('MASHU_')]:
        env.pop(k)                                  # 重放不碰正在跑的麻薯
    ids = list(scene.get('tests') or [])
    replay = scene.get('replay')
    if replay:
        ids.append(Path(replay).stem)
    if not ids:
        return dict(id=scene['id'], runs=0, passed=0, ok=False, secs=0, out='场景没有写 tests 或 replay')
    t0 = time.time()
    passed, tail = 0, ''
    for _ in range(max(1, int(times))):
        try:
            r = subprocess.run([sys.executable, '-m', 'unittest', '-q', *ids], cwd=tests_dir, env=env, capture_output=True, text=True,
                               timeout=SCENE_TIMEOUT)
            good, tail = r.returncode == 0, ((r.stdout or '') + (r.stderr or '')).strip()[-500:]
        except subprocess.TimeoutExpired:
            good, tail = False, f'超时（{SCENE_TIMEOUT} 秒）'
        if good:
            passed += 1
        else:
            break                                    # 失败就不用再跑了：pass^N 已经不成立
    return dict(id=scene['id'], title=scene.get('title') or '', incident=scene.get('incident') or '', runs=int(times), passed=passed,
                ok=passed == int(times), secs=round(time.time() - t0, 1), out=tail if passed != int(times) else '')


def run_all(conn=None, times=None, only=None, root=None):
    times = int(times or cfg('self_iterate_regress_times') or 3)
    res = [run_scene(s, times, root) for s in load_scenes(root) if not only or s['id'] in only]
    if conn is not None and not only:
        studio.meta_set(conn, 'selfiter_regress_last', json.dumps(dict(at=time.time(), times=times, results=res), ensure_ascii=False))
        for r in res:
            if not r['ok']:
                studio.log_event(conn, 'selfiter-regress', level='warn', scene=r['id'], passed=r['passed'], runs=r['runs'])
    return res


def last_results(conn):
    raw = studio.meta_get(conn, 'selfiter_regress_last')
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


def scene_ok(conn, scene_id):
    """最近一次整组回归里这个场景的结果：True / False；没跑过返回 None。"""
    for r in (last_results(conn).get('results') or []):
        if r['id'] == scene_id:
            return bool(r['ok'])
    return None


def section_text(conn):
    """日报素材里的「回归场景」一节。"""
    last = last_results(conn)
    scenes = load_scenes()
    if not scenes:
        return '## 回归场景\n- tests/regressions 里还没有场景'
    out = [f'## 回归场景（tests/regressions，每个连跑 {last.get("times") or cfg("self_iterate_regress_times")} 次都要通过）']
    res = {r['id']: r for r in (last.get('results') or [])}
    for s in scenes:
        r = res.get(s['id'])
        out.append(f'- {s["id"]}（{s.get("incident") or s.get("title") or ""}）：'
                   + ('还没跑过' if not r else ('通过' if r['ok'] else f'**失败**（{r["passed"]}/{r["runs"]}）：{r["out"][-200:]}')))
    return '\n'.join(out)
