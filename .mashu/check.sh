#!/usr/bin/env bash
set -eu
[ -x /opt/homebrew/bin/python3 ] && export PATH="/opt/homebrew/bin:$PATH"  # 需要 hashlib.scrypt（远程网关）
# 全机只跑一份全量检查：锁和排队逻辑在 mashu/testlock.py（flock /tmp/mashu-check.lock，排队时打印前面是谁在跑，nice 10，
# 不继承锁 fd 给子进程）。直接敲 python3 -m unittest discover -s tests 也会在 tests/test_00_lock.py 里排同一把锁。
if [[ "${MASHU_CHECK_LOCKED:-}" != 1 ]]; then
  exec python3 "$(dirname "$0")/../mashu/testlock.py" -- bash "$0" "$@"
fi
cd "$(dirname "$0")/.."
# 单测按测试类切块限量并行 + nice 10 降优先级，避免跟网页服务抢 CPU（bin/mashu-dev test 不带参数走同一个调度器）：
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
  # #59：按测试类切块、上次最慢的先跑；跑完打印总耗时（超 180 秒 WARN）和单个超过 5 秒的用例。实现在 mashu/testlock.py suite()。
  python3 mashu/testlock.py --suite tests || exit 1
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
