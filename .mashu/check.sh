#!/usr/bin/env bash
set -eu
[ -x /opt/homebrew/bin/python3 ] && export PATH="/opt/homebrew/bin:$PATH"  # 需要 hashlib.scrypt（远程网关）
# 全机只跑一份全量检查：用 state 外的锁文件 flock 排队（不继承锁 fd 给子进程，防 tmux 等后台进程占锁）。
LOCK_FILE="${MASHU_CHECK_LOCK:-/tmp/mashu-check.lock}"
if [[ "${MASHU_CHECK_LOCKED:-}" != 1 ]]; then
  exec python3 -c '
import fcntl, os, signal, subprocess, sys
lock, script, args = sys.argv[1], sys.argv[2], sys.argv[3:]
fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o666)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    print("另一份检查在跑，排队中", flush=True)
    fcntl.flock(fd, fcntl.LOCK_EX)
env = dict(os.environ, MASHU_CHECK_LOCKED="1")
proc = subprocess.Popen(["bash", script, *args], env=env)
def _fwd(signum, _frame):
    if proc.poll() is None:
        proc.send_signal(signum)
for sig in (signal.SIGTERM, signal.SIGINT):
    signal.signal(sig, _fwd)
raise SystemExit(proc.wait())
' "$LOCK_FILE" "$0" "$@"
fi
cd "$(dirname "$0")/.."
# 单测按模块限量并行 + nice 10 降优先级，避免跟网页服务抢 CPU：
# 默认并发上限 min(4, 核数/2)，可用 MASHU_TEST_JOBS 覆盖；MASHU_TEST_SERIAL=1 退回串行。
# 禁止单测触发后台 opencode/gemini 模型刷新（否则每个临时目录残留 62 MB .opencode/node_modules）。
export MASHU_NO_BG_REFRESH=1
# 隔离单测对用户全局 ~/.gemini 的写入（避免临时 worktree 里的 check.sh 覆盖正式 ~/.gemini/config/hooks.json）。
_MASHU_CHECK_GEMINI_TMP=""
if [[ -z "${MASHU_AGY_HOOKS:-}" || -z "${MASHU_GEMINI_HOME:-}" ]]; then
  _MASHU_CHECK_GEMINI_TMP="$(mktemp -d "${TMPDIR:-/tmp}/mashu-check-gemini.XXXXXX")"
  trap '[[ -n "${_MASHU_CHECK_GEMINI_TMP:-}" ]] && rm -rf "$_MASHU_CHECK_GEMINI_TMP"' EXIT
  export MASHU_AGY_HOOKS="${MASHU_AGY_HOOKS:-$_MASHU_CHECK_GEMINI_TMP/hooks.json}"
  export MASHU_GEMINI_HOME="${MASHU_GEMINI_HOME:-$_MASHU_CHECK_GEMINI_TMP/antigravity-cli}"
fi
if [[ "${MASHU_TEST_SERIAL:-}" == 1 ]]; then
  nice -n 10 python3 -m unittest discover -s tests || { echo 'ERROR 麻薯单测失败'; exit 1; }
else
  python3 - <<'PY'
import concurrent.futures, glob, os, re, subprocess, sys

cpus = os.cpu_count() or 2
default_jobs = min(4, max(1, cpus // 2))
raw_jobs = os.environ.get('MASHU_TEST_JOBS', '').strip()
if raw_jobs:
    try:
        jobs = max(1, int(raw_jobs))
    except ValueError:
        sys.stderr.write(f'ERROR 非法 MASHU_TEST_JOBS={raw_jobs!r}\n')
        raise SystemExit(2)
else:
    jobs = default_jobs

mods = sorted(
    (os.path.basename(p) for p in glob.glob('tests/test_*.py') if not p.endswith('_harness.py')),  # *_harness.py 是被其他测试 import 的辅助模块，没有用例
    key=lambda m: (-os.path.getsize(os.path.join('tests', m)), m),
)
if not mods:
    print('ERROR 未找到 tests/test_*.py')
    raise SystemExit(1)

def run_mod(name):
    p = subprocess.run(
        ['nice', '-n', '10', sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-p', name],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    return name, p.returncode, p.stdout or ''

results = []
with concurrent.futures.ThreadPoolExecutor(max_workers=min(jobs, len(mods))) as ex:
    futs = [ex.submit(run_mod, m) for m in mods]
    for fut in concurrent.futures.as_completed(futs):
        results.append(fut.result())

results.sort(key=lambda x: x[0])
total = 0
failed = []
for name, rc, out in results:
    matches = re.findall(r'^Ran (\d+) tests? in ', out, flags=re.M)
    if matches:
        total += int(matches[-1])
    if rc != 0:
        failed.append((name, out))

def fail_blocks(out):
    """#127：每个失败用例的 unittest 块（FAIL/ERROR 头 + 断言全文），不截断；拿不到块时返回空列表。"""
    sep = '=' * 70
    parts = ('\n' + out).split('\n' + sep + '\n')     # 前补换行：第一个块前面没有空行也能切到
    blocks = []
    for p in parts[1:]:
        if not re.match(r'(FAIL|ERROR): ', p):
            continue
        blocks.append(sep + '\n' + re.split(r'\n-{70}\nRan ', p)[0].rstrip('\n'))
    return blocks

if failed:
    for name, out in failed:
        print(f'---------- {name} ----------')
        blocks = fail_blocks(out)
        if blocks:
            print('\n'.join(blocks))
            print(f'---------- {name} 失败用例 {len(blocks)} 个（全文如上）----------')
        else:
            lines = out.splitlines()
            print('\n'.join(lines[-60:]))
    print('ERROR 麻薯单测失败：' + ' '.join(n for n, _ in failed))
    raise SystemExit(1)

print(f'Ran {total} tests（{len(mods)} 个模块，并发上限 {jobs}，nice 10）')
print('OK')
PY
fi
# 状态接口测速（#69）：改到 mashu/studio.py 或 mashu/server.py（相对线上版本或工作区未提交）时，
# 用工作区代码和真实数据只读副本跑一次 status_data，超 5 秒、出错、拿不到真实数据（未验证）都不算通过。
# mashu release 自己在门禁里测，会传 MASHU_STATE_PROBE=skip。
if [[ "${MASHU_STATE_PROBE:-}" != skip ]]; then
  STATE_DIR="${MASHU_HOME:-state}"
  base="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("sha",""))' "$STATE_DIR/runtime.json" 2>/dev/null || true)"
  changed="$( { [[ -n "$base" ]] && git diff --name-only "$base" HEAD 2>/dev/null; git diff --name-only HEAD 2>/dev/null; } | sort -u || true)"
  if [[ -z "$base" ]] || grep -qxE 'mashu/(studio|server)\.py' <<<"$changed"; then
    MASHU_HOME="$STATE_DIR" bin/mashu-dev state-probe || { echo 'ERROR 状态接口测速未通过（见上一行；未验证也不算通过）'; exit 1; }
  else
    echo '状态接口测速：未改 studio.py / server.py，跳过'
  fi
fi
# 上下文预算（#52）：改到提示词模板、麻薯记忆 / 守则、法典、项目规则、子脑人格与记忆时跑一次，超标只警告、不拦。
# 明细（按会话拆分、hook 注入）跑 mashu context。
ctx_base="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("sha",""))' "${MASHU_HOME:-state}/runtime.json" 2>/dev/null || true)"
ctx_changed="$( { [[ -n "$ctx_base" ]] && git diff --name-only "$ctx_base" HEAD 2>/dev/null; git diff --name-only HEAD 2>/dev/null; } | sort -u || true)"
if [[ -z "$ctx_base" ]] || grep -qE '^(mashu/prompts/|docs/memory/|docs/brain/|\.mashu/(codex|rules)\.md$|mashu/context_budget\.py$)' <<<"$ctx_changed"; then
  python3 mashu/context_budget.py --root . --memory "${MASHU_MEMORY:-docs/memory}" || true
fi
if [[ "${MASHU_DOCS_MANAGED:-}" != 1 ]]; then
  python3 skills/caesar-docs/scripts/caesar_docs.py validate
fi
