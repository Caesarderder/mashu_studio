# 把一台电脑上的麻薯接入远程网站

> 网站：**https://<网关IP>:9443**（地址栏要写全 `https://`，只写 IP 和端口会被当成 http 而报 400）
> 真实地址不进仓库：见本机 `deploy/CONNECT.local.md`（已 gitignore），或问仓库主人。
> 这篇可以直接交给那台电脑上的麻薯（AI）照着做。只有第 2 步要人在网页上点。

## 0. 前提（在要接入的那台 Mac 上检查）

```bash
cd <麻薯目录>                                   # 例如 ~/workspace2/mashu_studio
git pull                                        # 拿到远程接入代码
ls bin/mashu-remote connector/ gateway/mux.py   # 三个都要在
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8770/   # 本机麻薯在跑，应输出 200
python3 --version                               # 3.9 及以上
```

`bin/mashu-remote` 不存在，说明代码还没更新到这台电脑：先 `git pull`。拉不到就从已接入的电脑拷 `bin/mashu-remote`、`connector/`、`gateway/` 三样到同一个麻薯目录。

## 1. 账号（人做）

- 没账号：找管理员在网站「账号」页建一个。
- 一个账号可以在多台电脑、多个浏览器同时登录，各端互不挤下线。只有改密码（其他端下线）、点「全部退出」、被管理员停用时才会下线。

## 2. 在网站上绑定这台设备，拿到设备码（人做）

1. 浏览器打开 https://<网关IP>:9443 并登录。
2. 进入「我的设备」页，点「绑定设备」。设备名只能用小写字母、数字和 `-`，例如 `office-mac`。
3. 页面会给出一行命令，形如：
   ```bash
   bin/mashu-remote register mdc_xxxxxxxx --gateway https://<网关IP>:9443 && bin/mashu-remote install
   ```
   设备码 **1 小时内有效，只能用一次**。过期了就在「我的设备」里对这台设备点「重新绑定（新命令）」。

把这一行命令发给那台电脑上的麻薯，或者自己在终端里执行。

## 3. 在这台 Mac 上注册并常驻（麻薯可代做）

```bash
cd <麻薯目录>
bin/mashu-remote register <设备码> --gateway https://<网关IP>:9443
bin/mashu-remote install     # 安装 launchd 守护：开机自启、崩溃后拉起、断线自动重连
bin/mashu-remote status      # 应显示已注册，守护在运行，并且已连上
```

- 本机麻薯不在 `127.0.0.1:8770` 时，在 register 或 install 后面加 `--target 127.0.0.1:<端口>`。
- 设备密钥保存在 `~/.mashu-remote/device.json`（权限 0600），不要发给别人，也不要提交到 git。
- 日志在 `~/.mashu-remote/connector.log`。

## 4. 验证

1. 在任意电脑的浏览器打开 https://<网关IP>:9443 并登录。设备列表里这台设备显示「在线」后，点「打开」。
2. 网站会在新标签页打开这台设备的麻薯，地址是 `https://<网关IP>:94xx`，每台设备一个端口。在里面能看到会话，也能发消息。

## 5. 分享给别人 / 访客

- **分享**：「我的设备」→ 选中这台设备 →「分享」，填对方的用户名，选「只读」或「可控制」，随时可以取消。
- **访客链接**：给没有账号的人临时用。设置有效期和可用次数，链接只显示一次，撤销后立即失效。

## 6. 常见问题

| 现象 | 处理 |
| --- | --- |
| 浏览器报 400「plain HTTP request was sent to HTTPS port」 | 地址前面补上 `https://` |
| `register` 报设备码无效 | 设备码过期或已经用过，在网站上重新生成 |
| `status` 显示未连上 | 看 `~/.mashu-remote/connector.log`；确认本机麻薯在跑；确认网络能访问 `https://<网关IP>:9443` |
| 网站上设备是「离线」 | 先跑 `bin/mashu-remote status`，再 `launchctl list \| grep mashu` 确认守护在运行 |
| 设备里点文件没有打开访达 | 这是预期行为：远程访问时，文件在浏览器里打开或下载 |

## 7. 停用 / 解绑

```bash
bin/mashu-remote uninstall            # 停止守护
bin/mashu-remote uninstall --forget   # 同时删除本机设备密钥
```

在网站「我的设备」里删除这台设备后，它的密钥立即失效。
