#!/usr/bin/env bash
set -eu
[ -x /opt/homebrew/bin/python3 ] && export PATH="/opt/homebrew/bin:$PATH"  # 需要 hashlib.scrypt（远程网关）
cd "$(dirname "$0")/.."
export MASHU_NO_BG_REFRESH=1
export PYTHONDONTWRITEBYTECODE=1
# 全量自己在登记后取全机锁。文档检查与测速各自记时。
suite_args=(--suite tests --strict-budget)
[[ "${MASHU_TEST_SERIAL:-}" != 1 ]] || suite_args+=(--serial)
python3 -B mashu/testlock.py "${suite_args[@]}"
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
