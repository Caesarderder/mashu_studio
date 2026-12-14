---
km_id: reference.gateway-superadmin
km_type: reference
domain: mashu
status: active
owner: mashu
last_verified: 2026-12-14
source_of_truth:
  - gateway/app.py
  - gateway/superadmin.py
  - gateway/superadmin_store.py
  - gateway/__main__.py
validated_by:
  - tests/test_gateway_superadmin.py
tags:
  - domain:mashu
related:
  - reference.mashu-commands
---

# 网关超级管理员

超级管理员以一个启用的正式管理员账号为基础。网关数据库只允许一个绑定，按服务端生成且随账号实例创建的标识识别。创建、修改账号和访客链接的入口只接受普通角色。普通管理员仍可管理其他普通账号、停启或删除设备、撤销访客链接。设备的所有权、普通分享和超管访问分别判断。设备邮箱按实际主人或分享路由，设备所有者专属的试玩、兑换和兑换详情继续检查实际所有权。

## 迁移、绑定和恢复

- 网关启动时幂等补齐 `gateway_account_identity`、唯一绑定 `gateway_superadmin`、授权数据版本、确认单和部署核对码表、访客授权范围表，以及 `devices.connection_epoch`。原账号、设备、会话和分享保留，迁移默认没有超级管理员。无需新增配置字段。
- 部署负责人先确认本次发布和目标人。本人用目标账号登录网关，在「个人设置 → 核对部署账号」重新输入本人密码和已启用的 TOTP，核对账号与标识。部署核对码绑定该账号实例和当前会话，5 分钟内一次有效。本人把核对码直接录入获准的部署终端，不放进命令行参数、群聊、工单或文档。
- 部署负责人在网关服务器使用受信任的配置运行 `python3 -m gateway --config <配置路径> superadmin-bind <账号标识>`，在提示处输入核对码。绑定后该账号所有旧会话失效，本人重新登录后看到「超级管理员」。可用 `python3 -m gateway --config <配置路径> users` 核对只有一行显示 `superadmin`，再检查网关审计。
- 失去凭据时，由获准的部署负责人先执行 `python3 -m gateway --config <配置路径> superadmin-revoke <账号标识>`。撤销立即收回超管权限并注销该账号的主站及设备会话。随后按现有 `passwd` 或 `reset-totp` 恢复本人账号。本人重新登录并核对后再绑定。旧核对码和旧确认单不能复用。
- 回滚前先用新版撤销绑定并核对审计，关闭超管权限，再按发布流程切回旧网关程序。新增表和字段可保留。依赖新授权范围的跨主人访客权限在旧版会失效。已经提交的改名、分享、所有权变更、解绑和删除仍保留。部署前保存网关数据库的一致性快照，只有明确获批的数据恢复才使用该快照。转移或解绑后如需重连，由实际主人或超管生成新绑定命令。

## 设备和账号管理

- 「设备」按设备名、显示名或主人检索。停用的设备仍可在管理页找到，先启用再访问。超管对在线且已启用设备的控制能力来自网关绑定。该能力不写入分享表，设备主人保持可辨认。
- 「设备管理」可修改显示名、启停、生成绑定命令、分享、转移、解绑和删除。更换绑定命令会让旧命令作废，新命令成功登记时替换旧密钥。解绑保留登记、主人、分享和本机资料，清理旧密钥及未用绑定命令。删除会清掉网关登记和相关授权。
- 转移默认撤销旧主人、正式分享和该设备的访客访问，清理原连接器密钥、绑定命令、设备会话和设备邮箱待收发消息。勾选「保留其他账号的正式分享」只保留双方主人之外账号的既有正式分享。多设备访客链接保留仍获授权的其他设备，受影响的设备从链接移除。新主人重新登记连接器。
- 独立注册的访客和普通账号可接受普通分享。通过临时链接注册的访客可收到有上限的跨设备分享，沿用原链接的实际到期时间、撤销状态和权限上限。停用账号或已撤销、到期的访客链接无法访问设备。临时访客原角色不能提升为正式账号。超管可创建跨主人的访客链接，链接只对发出时选定的设备生效。
- 「账号」可创建账号、编辑备注、调整普通角色、停启、撤销会话、重置密码或 TOTP、删除账号。唯一超管账号受保护。变更本人密码通过本人密码和已启用的 TOTP 确认。超管初次生成二次验证密钥也须确认本人密码。
- 「审计」记载操作时间、操作者、目标、权限变化及结果，可翻查历史记录。密码、TOTP 及各类核对码、设备密钥与登录令牌不进入审计。

## 网关 API

- `GET /auth/me` 和 `GET /api/admin/users` 可以返回有效角色 `superadmin`。写入角色仍只接受 `admin`、`member`、`guest`。
- `GET /api/devices`、`GET /api/overview` 及超管的 `GET /api/my/devices` 返回设备实际所有权和 `access_source`（`owner`、`share` 或 `superadmin`）。停用设备没有可用的代理权限。
- `POST /api/my/devices/<id>/transfer` 接受 `username` 与可选的 `keep_shares: true`。`POST /api/my/devices/<id>/unlink` 保留网关登记并吊销连接器。只有超管可调用这两个接口。
- 超管的敏感写请求在原 URL 和方法上发送 `X-Mashu-Confirmation: prepare` 及原变更对象。服务端返回操作者、动作、影响、`need_totp`、两分钟有效的 `confirmation`。随后用 `apply` 提交 `{confirmation, changes, password, totp}`，或用 `cancel` 和 `{confirmation}` 取消。业务参数与准备时一致，凭据只用于在网关复核身份。服务端重查权限与版本，在同一数据库事务内消费确认、写入变更和审计。确认期间其他授权写入也可能触发重新核对，设备心跳和读取不触发。
- 固定错误码包括 `confirmation_required`（428）、`confirmation_invalid` 与 `confirmation_conflict`（409）、`admin_required`、`superadmin_required`、`invalid_credentials`（403）及 `device_disabled`（403）。
- `POST /api/superadmin/deployment-proof` 只接受未绑定时本人已登录的启用管理员会话，另收 `password` 和已启用时的 `totp`。它签发短时核对码，绑定仍由部署终端执行。`GET /api/admin/audit` 以 `before` 继续翻查。
