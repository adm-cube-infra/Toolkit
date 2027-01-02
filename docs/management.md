# 管理机安装与接管

[部署总览](../Deploy.md) · [命令速查](commands.md) · [故障排查](troubleshooting.md)

[手动冷备与重装恢复](backup-restore.md) · 更新不会自动生成冷备份。

适用于一台专用 Debian 13 管理机，支持 amd64 和 arm64。整机只部署一份管理端 Toolkit。它协调 SSO、Portal、管理节点 SSH 和可选的 BMC RADIUS。业务应用和计算节点使用各自的 Toolkit。门户不需要为管理机签发接入令牌。

## 部署前

- 以 root 操作。保留带外控制台或第二条管理员会话。确认本地应急账号能独立登录并提权。安装会修改 PAM、NSS、SSSD、SSH 和 sudo，完成后先用新会话验收，再退出原有连接。
- 管理机须有固定内网 IPv4、正确的系统时间和 DNS。假设 `host_suffix` 留空，`id.<内网域>` 和 `portal.<内网域>` 均须唯一解析到管理机。`transport: dns` 时，`management.<内网域>` 也须如此。有后缀时将后缀拼在首个标签后，如 `id-west`。内外网域名必须不同。
- 准备系统信任且覆盖上述 ID 和 Portal 域名的 HTTPS 完整证书链和匹配的无口令私钥。私钥只允许管理员读取。私有 CA 签发的证书须先在所有客户端和管理机建立信任。Toolkit 只引用共享 HTTPS 文件。其后另行生成的内部 CA 用于目录和节点通信。
- 管理端占用全部 IPv4 接口及系统启用的 IPv6 接口的 TCP 443、管理 IP 的 TCP 636 和回环 TCP 9000。Portal 使用独立 PostgreSQL 容器，仅监听本机 Unix 套接字，端口编号 15432。宿主机只需客户端，首次部署不会安装 PostgreSQL 服务端。检查防火墙和路由，只向所需内网开放管理接口。RADIUS 启用后按设备地址限制 UDP 访问。
- 双栈时为 ID 和 Portal 配置同一内网主机的 A、AAAA 记录。固定管理地址、接入网络和 LDAP 仍走 IPv4。动态 IPv6 仅需更新 DNS，通配监听无需修改。分别检验 IPv4、IPv6 指向的登录页与回跳，确认 IPv6 对 `/join/install.py`、`/cube-toolkit/`、`/cube-node/` 返回 404 或拒绝连接。不要只用浏览器自动选路测试。管理机为 SSSD 的 Cube 域设置 `lookup_family_order = ipv4_only`。升级时只补充缺失的配置，发现自定义地址族顺序会停止并要求复核。管理机直连 SSH 沿用原 sshd 的监听范围，按[计算节点指南](compute.md)核对双栈。
- 不可与已有 `/root/lab`、Cube 服务、SSSD 站点、NSS 数据库或同名 Compose 项目混装。检查系统盘空间、实际挂载及备份位置。已手工部署的环境需要单独迁移，不能直接运行本安装器接管。

## 配置与首次启动

先在新管理机完成[环境准备与版本固定](preparation.md)，再从 Toolkit 根目录执行。初次 `bin/init` 生成唯一管理 UUID 和权限为 0600 的 `config.yaml`。它不会覆盖已有文件。

```sh
bin/init
editor config.yaml
bin/check
bin/prepare
bin/up
bin/status
```

`bin/up` 包含检查及准备步骤。单独执行它们便于排查环境问题。`bin/check` 会读取锁定版本的源码并运行各仓库的配置检查。首次安装需要可用的 Debian 软件源、Git 源码和锁定容器镜像。使用管理员预置的离线源码时，在 `runtime/src/{SSO,Portal,Compute,BMC}` 分别放置对应 `versions.lock` 版本。没有 Git 元数据的目录须由管理员预先核对内容并创建 `runtime/offline` 空文件。未选择 BMC 可省略该源码。

配置字段、离线客户端与隔离邮箱见[配置参考](configuration.md)。
首装成功后会从 config.yaml 移除一次性字段。authentik 自己的受保护环境文件仍保存初始凭据。初始管理员为 `akadmin`。首次密码位于管理机 `/root/lab/auth/.env` 的 `AUTHENTIK_BOOTSTRAP_PASSWORD`。在受保护的管理员终端查看并按站点要求更换。该文件同时包含数据库凭据和引导令牌，请勿复制到工单、日志或版本库。

## 验收与故障定位

1. 检查 `bin/status` 和 `bin/logs`。后者只显示管理单元状态变更。需要详细诊断时在管理机查看相应 systemd 日志并脱敏。禁止公开完整的 Docker inspect、Compose 展开结果或环境文件。
2. 确认 `/root/lab` 指向 `本实例 Toolkit 下的 data/lab`，SSO 和 Portal 使用 `database.lock` 中同一个 PostgreSQL 18 镜像，各自的独立容器分别挂载 `data/lab/auth/database` 和 `data/portal-pg/db`。以下命令只读取归属、实例标识和运行状态。

```sh
readlink -f /root/lab
findmnt -T /root/lab/auth/database
docker inspect "$(docker compose -p auth ps -aq postgresql)" --format '{{range .Mounts}}{{println .Source .Destination}}{{end}}'
docker inspect "$(docker compose -p cube-portal-pg ps -aq portal-pg)" --format '{{range .Mounts}}{{println .Source .Destination}}{{end}}'
runuser -u postgres -- psql -X -h /var/lib/cube-portal-socket -p 15432 -d cube_portal -c 'SHOW data_directory' -c 'SHOW listen_addresses'
python3 /root/lab/cube-portal/database/identity.py
systemctl is-active cube-policy cube-slo cube-check cube-push cube-enroll.timer cube-roles.timer sssd ssh
sshd -t && visudo -c
```

3. 从接入网段访问内网 Portal，完成登录、管理员邮箱验证和注销。新开 SSH 会话验证本地应急访问。确认 `/join/install.py` 与 `/join/package.tgz` 可下载。安装阶段会回读两个文件并逐字节比较。
4. 启用了 BMC 时，首装未分配设备的 `cube-bmc-<Outpost UUID>-radius` 通常处于 `created` 或 `exited`。门户登记有效设备后才启动 RADIUS。在仍有其他设备的情况下只移除目标设备，禁止以移除整套管理端代替单台退役。

安装进度记录在 `runtime/state.json`。中断后先检查最后一个安装阶段和相关日志，修复原因再执行 `bin/up`。已完成的阶段会跳过。若引导脚本提示同名 LDAP 或 Portal 已存在，先核对原数据库和密钥，切勿删除进度记录或重复初始化。重复启动不重置账号、密钥或策略。已登记的配置发生变化时会拒绝继续，下载缓存路径除外。

## 停止、备份与恢复

- `bin/stop` 停止受管服务和数据库，保留容器与配置。本地 SSH、Nginx 本体和操作系统仍在运行。管理服务中断期间，目录登录、接入和策略变更会受影响。维护完成后用 `bin/start` 或 `bin/restart`。
- `bin/backup` 对运行中的管理端先停止再复制，结束后尝试恢复原运行状态。备份前检查两套 PostgreSQL 的运行状态和 PID 文件。若数据库意外重启或残留 PID 文件，先核实进程状态及数据库是否正常关闭，避免直接删除文件。在无接入、密钥轮换和发布操作的维护窗口执行。检查退出码、备份盘可用空间、归档可读性以及服务恢复情况。归档位于 `backups/`，含私钥和密码，须加密转存并限制访问。
- 备份含实例目录、配置、本地登记、两套数据库、内部 CA 和安装密钥，以及受管站点、单元、Portal 集成配置、已登记节点目录和受管连接公钥等。外部 HTTPS 证书、宿主机账号与 SSH 主机密钥、软件包、Docker 镜像及其他主机的数据需分别保管。另存相同版本的 Toolkit、版本锁和离线资源。重要环境还应保留管理机完整快照。
- 退役与原机重新安装见[移除指南](removal.md#管理端)。
- **系统重装或换机**按[管理端恢复](management-recovery.md)操作，先恢复同一维护窗口的管理端，再恢复 Web 和计算节点。

## 在役管理机升级

在原目录运行 [统一更新命令](upgrade.md#在原目录升级)。首次执行前确认磁盘能容纳冷备份、临时源码和镜像。停止新的策略变更、注册和证书轮换，等现有任务完成，保留本地应急终端。跨版本升级前另做整机快照。不要同时更新计算节点。

1. `bin/plan` 核对配置、目录、挂载、容器身份与目标版本。若站点文件、受管单元或 Compose 已手动修改，先核对归属和差异。已有部署不可通过修改 UUID 或重跑首装接管。
2. `bin/up` 从锁定版本在临时目录渲染组件，检查服务集合和镜像。版本升级会停止管理服务，管理员应在更新之前单独完成冷备份，然后更新受管程序、站点、服务单元和容器配置。升级到带版本标记的接入包后，才能更新使用对应锁的计算节点。
3. Portal 仅按文件名顺序执行 [增量迁移](../migrations/portal)，以数据库事务写入迁移记录和校验值。以往的迁移只读，不能改写、删减或在中间插入。新增迁移须兼容上一版程序，不包含显式事务控制。升级不重跑首次建库、默认用户、密钥生成或权限初始化。
4. 检查数据库路径、三个核心 UUID、认证就绪、管理服务、门户 API、RADIUS 和接入包回读。成功后运行 `bin/status`，再以真实账号验证登录。用 `bin/plan` 确认没有差异。

### 从原管理端 PostgreSQL 16 与 17 迁入

先在原版本执行 `bin/backup`，把归档移到独立位置。为两套新库、过渡副本和镜像预留空间。新版本 `bin/up` 在停止管理端写入后临时启动旧库，分别导出 SSO 容器内的 16 库和 Portal 宿主机上的 17 库，恢复到两个独立的 18 容器并核验实例。使用逻辑导入，数据库排序规则可能因原主机区域设置不同而变化。不要直接把旧主版本的数据目录挂到新镜像。其他主版本组合和非标准手工部署应单独设计迁移。

旧库与逻辑导出保留在 `runtime/pg-convert-*/`，请按敏感数据保管。原宿主机的 17-cube 集群改为手动启动，原绑定挂载停用。不要再启动该集群。升级不会卸载 PostgreSQL 软件包或关闭机器上的其他数据库。核对实际登录、授权、接入和冷备恢复后再安排旧环境清理。

### 修改配置

在原配置中修改 HTTPS 证书路径、续签同路径的证书或修改同模式 SMTP 配置后执行 `bin/up`。仅这些变化且实例正在运行时，只重载 Nginx 或重启门户策略服务，失败尝试恢复原配置。外部证书和密码文件的内容由管理员自行备份。修改 `portal.enrollment_network` 需要完整更新，执行前确认来源 IP 仍在允许范围。

变更域名、管理 IP、应急账号、初始管理员邮箱、SMTP 模式、BMC 模块开关与监听端口、Cloudflare 登记或凭据需要单独迁移。升级不会重写 PAM 和 SSH 登录规则。

### 失败处理

先核对最后一个成功阶段、`bin/status` 和备份文件。迁移事务失败时，未提交的 SQL 会回滚。程序切换失败时工具尝试恢复原代码、受管配置和原启停状态。已经提交的兼容迁移会保留。目标配置文件和锁也保留，修正原因后再执行 `bin/up`。若 authentik 新镜像已启动且数据库可能已迁移，或自动恢复核验失败，请暂停更新并用一致的整机快照或冷备份恢复。管理端不支持用 `bin/rollback` 降级数据库。

`bin/upgrade` 即使没有版本差异也会强制执行完整更新。`bin/build` 仅用于 Web。恢复已卸载的管理机时先用原配置运行 `bin/up`，确认恢复后再运行一次检查目标版本。

## 管理节点容器命名

Portal 使用 `cube-portal-<Portal UUID>-postgresql`。SSO 使用 `cube-sso-<SSO UUID>-<组件>`，组件为 `postgresql`、`server`、`worker` 和 `ldap`。管理节点与 SSO 各有自己的 UUID。

多台 BMC 共用 `cube-bmc-<Outpost UUID>-radius`。UUID 来自 authentik 的 Cube BMC Outpost，与单台设备的 UUID 分开保存。增删设备时容器名保持不变。Compose 项目仍为 `cube-bmc-radius`。

用项目和服务名定位容器，包含停止的实例。

```bash
docker compose -p auth ps -a
docker compose -p ldap ps -a
# 已安装 BMC 时执行
docker compose -p cube-bmc-radius ps -a
```

早于 UUID 容器命名的管理机须先迁移容器名及归属记录。直接使用 Docker 改名会触发归属保护。

## 组件参考

[SSO 手册](https://github.com/adm-cube-infra/SSO/blob/main/Deploy.md) · [Portal 手册](https://github.com/adm-cube-infra/Portal/blob/main/Deploy.md)

## 登录与找回密码

新装和升级均要在 authentik 原生后台按 [SSO 的验证方式设置](https://github.com/adm-cube-infra/SSO/blob/main/Deploy.md#禁止用户注册一次性恢复码) 手动关闭新增恢复码。先核查既有用户的验证方式。普通用户和超级管理员的注册菜单均应仅提供动态验证码和通行密钥。

用测试账号检查同页登录、邮箱收信和找回密码。已绑定第二因素的账号仍应要求验证。重置后在另一浏览器检查原网页会话已失效，并确认原 SSH 任务继续运行。隔离测试收件箱的配置见 [SMTP 设置](configuration.md)。
