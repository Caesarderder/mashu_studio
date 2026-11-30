#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/.."
# 单测按模块并行跑（各模块用独立临时目录和 tmux socket，互不干扰）：串行约 2.5 分钟，并行约 45 秒，
# 网页「重启服务」发布前要跑它，越快重启越快。MASHU_TEST_SERIAL=1 退回串行。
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
if [[ "${MASHU_DOCS_MANAGED:-}" != 1 ]]; then
  python3 skills/caesar-docs/scripts/caesar_docs.py validate
fi
