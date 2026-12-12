# 麻薯远程网关 · 部署说明

一个域名下，登录后同时操作多台 Mac 上的麻薯。每个账号绑定自己的设备，再把设备分享给别的账号（只读 / 可控制）；也可以给没有账号的人发访客链接。

```
手机 / 电脑浏览器 ──https──▶ [服务器] Caddy（TLS）──▶ 网关 gateway/（127.0.0.1:8780）
                                                        ▲  WebSocket（设备主动外连，多路复用 HTTP + SSE）
                                    [每台 Mac] bin/mashu-remote run ──▶ 本机麻薯 127.0.0.1:8770
```

- 主站 `https://mashu.geekcaesar.com`：登录、设备列表、账号 / 设备 / 访客链接 / 审计管理。
- 每台设备一个子域名 `https://<设备名>.mashu.geekcaesar.com`，麻薯网页原样可用；每个子域名的登录 cookie 相互隔离。
- Mac 不开任何入站端口；网关和 connector 都只用 Python 标准库，服务器只需要 `python3` 和 `caddy`。

## 一、服务器（一次性）

1. **DNS**（阿里云控制台，建议自己加）：
   - `mashu` → A 记录 → 服务器 IP
   - `*.mashu` → A 记录 → 服务器 IP（以后加设备不用再改 DNS）
2. **部署**（本机执行，默认只打印步骤；确认后加 `--apply`）：
   ```bash
   MASHU_GW_HOST=root@<服务器IP> MASHU_GW_SSH_KEY=~/.ssh/<私钥文件> deploy/deploy.sh          # 预演
   MASHU_GW_HOST=root@<服务器IP> MASHU_GW_SSH_KEY=~/.ssh/<私钥文件> deploy/deploy.sh --apply  # 执行
   ```
   做的事：装 python3 / caddy / ufw → 建系统用户 `mashu-gw` → 传 `gateway/`、`deploy/` 到 `/opt/mashu-gateway`
   → 首次写入 `/etc/mashu-gateway/gateway.json`（之后不覆盖）→ 装 `mashu-gateway.service` 并启动
   → 装 Caddyfile（旧的先备份）→ 防火墙只开 SSH / 80 / 443 → 自检 `/healthz`。
3. **建管理员**（服务器上，交互输入密码；会打印 TOTP 密钥，在验证器 App 里「手动输入密钥」）：
   ```bash
   cd /opt/mashu-gateway && sudo -u mashu-gw python3 -m gateway --config /etc/mashu-gateway/gateway.json init-admin <用户名>
   ```
4. **SSH 加固**（建议手动做，避免把自己锁在外面）：确认密钥能登录后，`/etc/ssh/sshd_config` 设
   `PasswordAuthentication no`，再 `systemctl reload ssh`。

### 证书：两种方案

| 方案 | 文件 | 条件 |
| --- | --- | --- |
| A 按需签（默认） | `deploy/Caddyfile` | 服务器 80、443 对公网开放。每个子域名首次访问时签证书，签前问网关 `/__gw/tls-ask`，只给主站和已登记的设备签 |
| B 阿里云 DNS-01 | `deploy/Caddyfile.alidns` | 80 不能用，或 HTTPS 想开在别的端口。需要带 alidns 插件的 caddy 和一个只有 DNS 权限的 RAM 子账号 AK（只写在服务器 `/etc/mashu-gateway/caddy.env`，权限 600）。改了端口时 `gateway.json` 里设 `"public_port": <端口>` |

用方案 B：`MASHU_GW_CADDYFILE=deploy/Caddyfile.alidns deploy/deploy.sh --apply`。

### 没有域名：IP 模式（当前线上用的方式）

服务器已有别的站点占着 80/443 时，网关用独立端口段、按端口区分设备：主站 `https://<IP>:9443`，设备依次分到 9444–9459（最多 16 台，删设备后端口复用）。
证书直接用服务器上的 Let's Encrypt IP 证书；不装 Caddy、不开 ufw，只新增 nginx 配置。

1. 传代码：`rsync -az --delete --exclude __pycache__ gateway/ root@<IP>:/opt/mashu-gateway/gateway/`，`deploy/` 同理。
2. 配置：`deploy/gateway.ipmode.example.json` → `/etc/mashu-gateway/gateway.json`（`route_by: "port"`、`public_port`、`device_port_base`）。
3. 服务：同上装 `mashu-gateway.service`。
4. nginx：`deploy/nginx-ipmode.conf` → `/etc/nginx/conf.d/mashu-gateway-ip.conf`，`nginx -t && systemctl reload nginx`。
5. 阿里云安全组入方向放行 TCP `9443/9459`。
6. 管理员：`… init-admin <用户名> --password-env --no-totp`（`MASHU_GW_PASSWORD` 传密码；不打印 TOTP 密钥，首次网页登录时自己扫码开启）。
7. 设备：`… device-add <设备名> --owner <用户名>`，在 Mac 上 `bin/mashu-remote register <码> --gateway https://<IP>:9443 && bin/mashu-remote install`。

回滚：`rm /etc/nginx/conf.d/mashu-gateway-ip.conf && systemctl reload nginx && systemctl disable --now mashu-gateway`，安全组删掉 9443/9459 那条。

## 二、每台 Mac

1. 用设备主人的账号登录主站 →「我的设备」→ 绑定一台设备（设备名就是子域名，如 `studio`）→ 页面给出一行命令。
   （不开网页也行：服务器上 `python3 -m gateway --config … device-add studio --owner <用户名>`。）
2. 在这台 Mac 的麻薯目录执行：
   ```bash
   bin/mashu-remote register <设备码> --gateway https://mashu.geekcaesar.com
   bin/mashu-remote install          # 装成 launchd 守护：开机自启、崩溃拉起、断线自动重连（≤20 秒退避）
   bin/mashu-remote status           # 看是否连上
   ```
   设备密钥存在 `~/.mashu-remote/device.json`（0600），日志在 `~/.mashu-remote/connector.log`。
3. 卸载：`bin/mashu-remote uninstall`（加 `--forget` 同时删本机密钥；在「我的设备」里删除设备会让密钥立即失效）。

远程访问时，聊天和文档里的图片、文件都经网关传输：点文件在浏览器里打开或下载，上传走网关（单个 50 MB 以内）；
「在访达中显示」在远程不可用（网关拒绝 `/api/reveal`），按钮变成「下载 / 打开」。

## 三、日常管理（主站网页）

- **账号与身份**：登录页可自助注册（用户名 + 密码，不用审核；每 IP 每小时最多 5 个，`allow_register=false` 可关闭）。新账号是「访客」：看不到任何麻薯、不能绑定设备。身份只有管理员能在「账号」页改：访客 / 开发者（库里的 `member`）/ 管理员。管理员和开发者都必须开二次验证（默认 `totp_required_roles=["admin","member"]`，登录后会先要求扫码绑定；服务器上 `gateway.json` 若覆盖了这一项要同步改）；访客不需要。访客链接来的访客仍可用。
- **我的设备**：每个开发者 / 管理员都能绑定自己的设备；一台设备只对应一个麻薯，创建和编辑时可填「麻薯名字」（没填显示设备名）。设备主人可以把它分享给其他账号（包括自助注册的访客，只读 / 可控制），随时取消，取消即时生效；管理员不能替别人分享。
  被分享的人不能转分享。管理员也只有自己的设备和别人分享给他的设备能访问。
- **访客链接**：设备主人给自己的设备发；选设备、权限、有效期、可用次数，链接只显示一次。撤销或过期后，用它建的访客账号立即失效。
- **安全**：登录失败 5 次锁 15 分钟（同 IP 20 次）；会话 12 小时无操作或 7 天到期需重登；改密码踢掉其他登录；
  远程一律拒绝 `/api/reveal` 和带密钥的配置导出；只读权限拒绝所有写请求；写请求必须同源（防 CSRF / 跨设备串用）。
- **审计**：登录、管理操作、设备上下线、所有写请求（不记请求体）。

## 四、服务器命令速查

```bash
cd /opt/mashu-gateway
G="sudo -u mashu-gw python3 -m gateway --config /etc/mashu-gateway/gateway.json"
$G users                      # 列账号
$G passwd <用户名>            # 重置密码并踢下线
$G reset-totp <用户名>        # 重置二次验证
$G device-add <设备名> --owner <用户名>   # 加设备并打印注册命令
$G device-code <设备名>       # 重新生成设备码
journalctl -u mashu-gateway -f
```

重启：`systemctl restart mashu-gateway` 预期 <5 秒（收到 SIGTERM 立即断开设备隧道、SSE 和空闲连接，在途请求最多再等 3 秒；
日志里能看到「收到停止信号」）。设备 connector 会自动重连，通常几秒内回到在线。单元里 `TimeoutStopSec=15` 只是兜底。

## 五、回滚

- 网关：`systemctl stop mashu-gateway`（设备子域名全部不可用，Mac 本机麻薯不受影响）。
- Caddy：`cp /etc/caddy/Caddyfile.bak.<时间> /etc/caddy/Caddyfile && systemctl reload caddy`。
- Mac：`bin/mashu-remote uninstall`。
