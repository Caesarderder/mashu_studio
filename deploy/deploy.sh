#!/usr/bin/env bash
# 麻薯远程网关 · 部署到服务器（Debian / Ubuntu + systemd）
#
# 默认只打印要执行的步骤（不连服务器）；确认无误后加 --apply 才真正执行。
# 本脚本不含、也不会上传任何密钥。服务器上的账号由 init-admin 交互创建。
#
# 用法：
#   MASHU_GW_HOST=root@1.2.3.4 [MASHU_GW_SSH_PORT=22] [MASHU_GW_SSH_KEY=~/.ssh/id_ed25519] \
#   [MASHU_GW_CADDYFILE=deploy/Caddyfile] deploy/deploy.sh [--apply]
#
# 部署后：
#   ssh … 'cd /opt/mashu-gateway && sudo -u mashu-gw python3 -m gateway --config /etc/mashu-gateway/gateway.json init-admin <用户名>'
set -euo pipefail

cd "$(dirname "$0")/.."
APPLY=0
[[ "${1:-}" == "--apply" ]] && APPLY=1

HOST="${MASHU_GW_HOST:-}"
if [[ -z "$HOST" ]]; then
  echo "需要 MASHU_GW_HOST（例如 root@1.2.3.4）" >&2
  exit 2
fi
PORT="${MASHU_GW_SSH_PORT:-22}"
CADDYFILE="${MASHU_GW_CADDYFILE:-deploy/Caddyfile}"
SSH_OPTS=(-p "$PORT" -o BatchMode=yes -o StrictHostKeyChecking=accept-new)
[[ -n "${MASHU_GW_SSH_KEY:-}" ]] && SSH_OPTS+=(-i "$MASHU_GW_SSH_KEY")
RSYNC_SSH="ssh ${SSH_OPTS[*]}"

run() {
  echo "+ $*"
  if [[ $APPLY == 1 ]]; then "$@"; fi
}
remote() {
  echo "+ [远端] $1"
  if [[ $APPLY == 1 ]]; then ssh "${SSH_OPTS[@]}" "$HOST" "set -euo pipefail; $1"; fi
}

[[ $APPLY == 1 ]] || echo "== 预演模式：只打印步骤，加 --apply 才执行 =="

# 仅给已有发布尝试且源文件与提交一致的实际部署记回执。
if [[ "$APPLY" == 1 ]]; then
  release_sha="$(git rev-parse --verify HEAD 2>/dev/null || true)"
  release_dirty="$(git status --porcelain --untracked-files=all -- gateway deploy 2>/dev/null || echo unknown)"
  if [[ -n "$release_sha" && -z "$release_dirty" ]]; then
    release_home="${MASHU_HOME:-$PWD/state}"
    release_attempt="$(python3 -B -c 'from mashu import release_progress as r; import sys; print(r.deployed_attempt(*sys.argv[1:]) or "")' "$release_home" "$release_sha" || true)"
    if [[ -n "$release_attempt" ]]; then
      started=$SECONDS
      gateway_receipt() {
        python3 -B -c 'from mashu import release_progress as r; import sys; home, sha, attempt, status, secs, reason = sys.argv[1:]; r.receipt(home, sha, "gateway", status, attempt=attempt, seconds=float(secs), reason=reason)' \
          "$release_home" "$release_sha" "$release_attempt" "$1" "$((SECONDS-started))" "$2" || true
      }
      gateway_done() {
        rc=$?
        if [[ "$rc" != 0 ]]; then
          gateway_receipt failed '网关部署或健康检查失败'
        elif [[ "$(git rev-parse HEAD)" == "$release_sha" &&
                -z "$(git status --porcelain --untracked-files=all -- gateway deploy)" ]]; then
          gateway_receipt completed ''
        else
          gateway_receipt unverified '部署期间源工作区有变化'
        fi
      }
      gateway_receipt running ''
      trap gateway_done EXIT
    fi
  fi
fi

# 1. 依赖：python3（标准库即可）、caddy、ufw
remote "command -v python3 >/dev/null || (apt-get update && apt-get install -y python3)"
remote "command -v caddy >/dev/null || (apt-get update && apt-get install -y debian-keyring debian-archive-keyring apt-transport-https curl gnupg \
  && curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg \
  && curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list \
  && apt-get update && apt-get install -y caddy)"

# 2. 系统用户与目录
remote "id mashu-gw >/dev/null 2>&1 || useradd --system --home /var/lib/mashu-gateway --shell /usr/sbin/nologin mashu-gw"
remote "install -d -m 755 /opt/mashu-gateway /opt/mashu-gateway/deploy && install -d -m 750 -o root -g mashu-gw /etc/mashu-gateway \
  && install -d -m 700 -o mashu-gw -g mashu-gw /var/lib/mashu-gateway"

# 3. 代码（只传 gateway/ 与 deploy/，不传麻薯本体和 state/）
run rsync -az --delete --exclude '__pycache__' -e "$RSYNC_SSH" gateway/ "$HOST:/opt/mashu-gateway/gateway/"
run rsync -az -e "$RSYNC_SSH" deploy/ "$HOST:/opt/mashu-gateway/deploy/"

# 4. 配置（已有就不覆盖）
remote "test -f /etc/mashu-gateway/gateway.json || install -m 640 -o root -g mashu-gw /opt/mashu-gateway/deploy/gateway.example.json /etc/mashu-gateway/gateway.json"

# 5. 网关服务
remote "install -m 644 /opt/mashu-gateway/deploy/mashu-gateway.service /etc/systemd/system/mashu-gateway.service \
  && systemctl daemon-reload && systemctl enable mashu-gateway && systemctl restart mashu-gateway"

# 6. Caddy（旧配置先备份）
remote "test -f /etc/caddy/Caddyfile && cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.bak.\$(date +%Y%m%d%H%M%S) || true"
remote "install -m 644 /opt/mashu-gateway/$CADDYFILE /etc/caddy/Caddyfile && caddy validate --config /etc/caddy/Caddyfile && systemctl reload caddy"

# 7. 防火墙：只开 SSH、80、443（方案 B 改了 HTTPS 端口时自己补开那个端口、可不开 80）
#    注意：服务器上还跑着别的服务时不要用本步（会挡掉它们的端口），改用 README「IP 模式」的手动步骤。
remote "command -v ufw >/dev/null || apt-get install -y ufw"
remote "ufw default deny incoming && ufw default allow outgoing && ufw allow OpenSSH && ufw allow 80/tcp && ufw allow 443/tcp && ufw --force enable"

# 8. 自检
remote "systemctl is-active mashu-gateway && curl -fsS -H 'Host: mashu.geekcaesar.com' http://127.0.0.1:8780/healthz"

cat <<'EOF'

下一步（在服务器上执行一次，交互输入密码，记下打印的 TOTP 密钥）：
  cd /opt/mashu-gateway && sudo -u mashu-gw python3 -m gateway --config /etc/mashu-gateway/gateway.json init-admin <用户名>
然后浏览器打开 https://mashu.geekcaesar.com 登录，在「设备管理」里添加设备、拿设备码。
EOF
