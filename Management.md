# 管理机安装与接管

适用于一台专用 Debian 13 管理机，支持 amd64 和 arm64。整机只部署一份管理端 Toolkit。它协调 SSO、Portal、管理节点 SSH 和可选的 BMC RADIUS。业务应用和计算节点使用各自的 Toolkit。门户不需要为管理机签发接入令牌。

## 部署前

- 以 root 操作。保留带外控制台或第二条管理员会话。确认本地应急账号能独立登录并提权。安装会修改 PAM、NSS、SSSD、SSH 和 sudo，完成后先用新会话验收，再退出原有连接。
- 管理机须有固定内网 IPv4、正确的系统时间和 DNS。假设 `host_suffix` 留空，`id.<内网域>` 和 `portal.<内网域>` 均须唯一解析到管理机。`transport: dns` 时，`management.<内网域>` 也须如此。有后缀时将后缀拼在首个标签后，如 `id-west`。内外网域名必须不同。
- 准备系统信任且覆盖上述 ID 和 Portal 域名的 HTTPS 完整证书链和匹配的无口令私钥。私钥只允许管理员读取。私有 CA 签发的证书须先在所有客户端和管理机建立信任。Toolkit 只引用共享 HTTPS 文件。其后另行生成的内部 CA 用于目录和节点通信。
- 管理端占用全部 IPv4 的 TCP 443、管理 IP 的 TCP 636 和回环 TCP 9000。Portal 使用本地 PostgreSQL Unix 套接字，端口编号 15432。检查防火墙和路由，只向所需内网开放管理接口。RADIUS 启用后按设备地址限制 UDP 访问。
- 不可与已有 `/root/lab`、Cube 服务、SSSD 站点、NSS 数据库或同名 Compose 项目混装。检查系统盘空间、实际挂载及备份位置。已手工部署的环境需要单独迁移，不能直接运行本安装器接管。

## 配置与首次启动

从 Toolkit 根目录执行。初次 `bin/init` 生成唯一管理 UUID 和权限为 0600 的 `config.yaml`。它不会覆盖已有文件。

```sh
bin/init
editor config.yaml
bin/check
bin/prepare
bin/up
bin/status
```

`bin/up` 包含检查及准备步骤。单独执行它们便于排查环境问题。`bin/check` 会读取锁定版本的源码并运行各仓库的配置检查。首次安装需要可用的 Debian 软件源、Git 源码和锁定容器镜像。使用管理员预置的离线源码时，在 `runtime/src/{SSO,Portal,Compute,BMC}` 分别放置对应 `versions.lock` 版本。没有 Git 元数据的目录须由管理员预先核对内容并创建 `runtime/offline` 空文件。未选择 BMC 可省略该源码。

| 配置 | 操作与影响 |
| --- | --- |
| `instance` | 保持初始化值。SSO 与 Portal 的独立 UUID 首次部署时生成并保存在 `runtime/state.json` 的 `core_ids`。 |
| `site` | 填写管理 IPv4、内外域名、可选后缀和传输模式。IP 模式仍要求浏览器域名可解析。配置外网域名不会自动发布公网入口。 |
| `tls` | 填写证书链与私钥的绝对路径。续签后检查证书匹配并执行 `nginx -t && systemctl reload nginx`。 |
| `portal` | 填写应急账号、真实的初始管理员邮箱和允许接入的 IPv4 CIDR。门户接入接口只允许管理 IP 及该网段。接入机器应直接到达内网 Portal。 |
| `smtp` | 生产使用 `starttls`，配置服务器、端口和发件地址。需要认证时填写用户名及权限为 0600 的密码文件绝对路径。 |
| `client_cache` | 为空时下载两个架构的 cloudflared。离线可填绝对目录，内含 `cloudflared-linux-amd64` 和 `cloudflared-linux-arm64` 两个普通文件。Compute 安装器会核对 ELF 架构及锁定的 SHA256。此项只控制客户端包下载。 |
| `bmc` | 初装时选择 `enabled: true` 可启用可选模块。设备端目标与实际监听都使用管理 IP 和配置的 `port`，默认 1812。单台设备仍需在门户登记并手工配置固件。 |

仅隔离测试可将 `smtp` 替换为以下配置。收件箱只绑定回环，验证码短暂存于内存，服务重启即丢失，不向外投递。

```yaml
smtp:
  mode: sink
  host: 127.0.0.1
  port: 10259
  sender: portal@example.org
  user: ""
  password_file: ""
```

初始管理员为 `akadmin`。首次密码位于管理机 `/root/lab/auth/.env` 的 `AUTHENTIK_BOOTSTRAP_PASSWORD`。在受保护的管理员终端查看并按站点要求更换。该文件同时包含数据库凭据和引导令牌，请勿复制到工单、日志或版本库。

## 验收与故障定位

1. 检查 `bin/status` 和 `bin/logs`。后者只显示管理单元状态变更。需要详细诊断时在管理机查看相应 systemd 日志并脱敏。禁止公开完整的 Docker inspect、Compose 展开结果或环境文件。
2. 确认 `/root/lab` 指向 `/var/lib/cube/<管理 UUID>/lab`，SSO PostgreSQL 挂载为 `lab/auth/database`，Portal PostgreSQL 为同一 UUID 下的 `portal-pg`。以下命令只读取归属、实例标识和运行状态。

```sh
readlink -f /root/lab
findmnt -T /root/lab/auth/database
docker inspect "$(docker compose -p auth ps -aq postgresql)" --format '{{range .Mounts}}{{println .Source .Destination}}{{end}}'
runuser -u postgres -- psql -X -p 15432 -d cube_portal -c 'SHOW data_directory' -c 'SHOW listen_addresses'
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
- `bin/remove` 用于整套管理端退役。先处理依赖该身份源的业务、节点和设备。命令在检查归属后撤下专属容器、网络、站点和服务单元，并恢复安装前的本地 SSH 相关文件。它保留数据目录、配置、密钥、本地服务账号、共享软件及恢复资料。不会逐台解除门户登记，也不会删除远端资源。管理端禁止自动 `purge`。
- **原机重新安装**可在原 Toolkit、目录和登记记录均完整时运行 `bin/up`。恢复先按重建后的 LDAP 网络更新访问规则，再加载 Nginx 站点。启动时会查询 Portal 数据库的实际目录，并从 Nginx 向 Portal 后端发送一次匿名请求，预期收到 HTTP 401。若恢复中断，修复故障再执行同一命令。若原有 SSH 配置被改动、端口重新占用或归属校验失败，必须先查明冲突。
- **灾难恢复**优先使用经过验证的同一时间点整机快照，在隔离环境中核验两套数据库与三个 UUID。冷备份用于组件级恢复。先把可信归档解至隔离的暂存目录，核对 PostgreSQL 主版本、数字 UID/GID、挂载和证书，再按各组件恢复流程处理。SSO 的 `auth/cube-instance.json` 必须匹配认证数据库，Portal 的 `guard/installation.key` 必须匹配策略数据库及 SSO 身份。文件解包会改变目录 inode，Toolkit 会拒绝直接接管替换后的目录。当前没有自动跨机恢复命令。禁止篡改归属记录或用 `--init` 绕过核验。

## 在役管理机升级

在原目录运行 [统一更新命令](README.md#在原目录升级)。首次执行前确认磁盘能容纳冷备份、临时源码和镜像。停止新的策略变更、注册和证书轮换，等现有任务完成，保留本地应急终端。跨版本升级前另做整机快照。不要同时更新计算节点。

1. `bin/plan` 核对配置、目录、挂载、容器身份与目标版本。若站点文件、受管单元或 Compose 已手动修改，先核对归属和差异。已有部署不可通过修改 UUID 或重跑首装接管。
2. `bin/up` 从锁定版本在临时目录渲染组件，检查服务集合和镜像。版本升级会停止管理服务，验证两套 PostgreSQL 已停止并生成冷备份，然后更新受管程序、站点、服务单元和容器配置。升级到带版本标记的接入包后，才能更新使用对应锁的计算节点。
3. Portal 仅按文件名顺序执行 [增量迁移](migrations/portal)，以数据库事务写入迁移记录和校验值。以往的迁移只读，不能改写、删减或在中间插入。新增迁移须兼容上一版程序，不包含显式事务控制。升级不重跑首次建库、默认用户、密钥生成或权限初始化。
4. 检查数据库路径、三个核心 UUID、认证就绪、管理服务、门户 API、RADIUS 和接入包回读。成功后运行 `bin/status`，再以真实账号验证登录。用 `bin/plan` 确认没有差异。

### 修改配置

在原配置中修改 HTTPS 证书路径、续签同路径的证书或修改同模式 SMTP 配置后执行 `bin/up`。仅这些变化且实例正在运行时，只重载 Nginx 或重启门户策略服务，失败尝试恢复原配置。外部证书和密码文件的内容由管理员自行备份。修改 `portal.enrollment_network` 需要完整更新，执行前确认来源 IP 仍在允许范围。

变更域名、管理 IP、应急账号、初始管理员邮箱、SMTP 模式、BMC 模块开关与监听端口、Cloudflare 登记或凭据需要单独迁移。升级不会重写 PAM 和 SSH 登录规则，也不执行 PostgreSQL 跨主版本升级。

### 失败处理

先核对最后一个成功阶段、`bin/status` 和备份文件。迁移事务失败时，未提交的 SQL 会回滚。程序切换失败时工具尝试恢复原代码、受管配置和原启停状态。已经提交的兼容迁移会保留。目标配置文件和锁也保留，修正原因后再执行 `bin/up`。若 authentik 新镜像已启动且数据库可能已迁移，或自动恢复核验失败，请暂停更新并用一致的整机快照或冷备份恢复。管理端不支持用 `bin/rollback` 降级数据库。

`bin/upgrade` 即使没有版本差异也会强制执行完整更新。`bin/build` 仅用于 Web。恢复已卸载的管理机时先用原配置运行 `bin/up`，确认恢复后再运行一次检查目标版本。

## 管理节点容器命名

SSO 使用 `cube-sso-<SSO UUID>-<组件>`，组件为 `postgresql`、`server`、`worker` 和 `ldap`。管理节点与 SSO 各有自己的 UUID。

多台 BMC 共用 `cube-bmc-<Outpost UUID>-radius`。UUID 来自 authentik 的 Cube BMC Outpost，与单台设备的 UUID 分开保存。增删设备时容器名保持不变。Compose 项目仍为 `cube-bmc-radius`。

用项目和服务名定位容器，包含停止的实例。

```bash
docker compose -p auth ps -a
docker compose -p ldap ps -a
# 已安装 BMC 时执行
docker compose -p cube-bmc-radius ps -a
```

早于 UUID 容器命名的管理机须先迁移容器名及归属记录。直接使用 Docker 改名会触发归属保护。
