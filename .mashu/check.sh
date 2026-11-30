#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/.."
# 单测按模块并行跑（各模块用独立临时目录和 tmux socket，互不干扰）：串行约 2.5 分钟，并行约 45 秒，
# 网页「重启服务」发布前要跑它，越快重启越快。MASHU_TEST_SERIAL=1 退回串行。
# 禁止单测触发后台 opencode/gemini 模型刷新（否则每个临时目录残留 62 MB .opencode/node_modules）。
export MASHU_NO_BG_REFRESH=1
if [[ "${MASHU_TEST_SERIAL:-}" == 1 ]]; then
  python3 -m unittest discover -s tests || { echo 'ERROR 麻薯单测失败'; exit 1; }
else
  LOG="$(mktemp -d "${TMPDIR:-/tmp}/mashu-check-XXXXXX")"
  trap 'rm -rf "$LOG"' EXIT
  pids=()
  for f in tests/test_*.py; do
    n="$(basename "$f")"
    python3 -m unittest discover -s tests -p "$n" >"$LOG/$n.log" 2>&1 &
    pids+=("$!:$n")
  done
  failed=()
  for p in "${pids[@]}"; do
    wait "${p%%:*}" || failed+=("${p#*:}")
  done
  total=0
  for f in "$LOG"/*.log; do
    c="$(sed -n 's/^Ran \([0-9]*\) tests\{0,1\} in .*/\1/p' "$f" | tail -1)"
    total=$((total + ${c:-0}))
  done
  if (( ${#failed[@]} )); then
    for n in "${failed[@]}"; do echo "---------- $n ----------"; tail -60 "$LOG/$n.log"; done
    echo "ERROR 麻薯单测失败：${failed[*]}"
    exit 1
  fi
  echo "Ran $total tests（${#pids[@]} 个模块并行）"
  echo OK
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
if [[ "${MASHU_DOCS_MANAGED:-}" != 1 ]]; then
  python3 skills/caesar-docs/scripts/caesar_docs.py validate
fi
