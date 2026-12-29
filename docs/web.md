# Web 业务机部署与维护

[部署总览](../Deploy.md) · [命令速查](commands.md) · [故障排查](troubleshooting.md)

[手动冷备与重装恢复](backup-restore.md) · 更新不会自动生成冷备份。

适用于 Debian 13 的 AMD64、ARM64 主机。AI、Usage、Ayakaleaf 分别使用配置中的 `ai`、`usage`、`overleaf`。本页供负责目标机和门户的管理员使用。

AI 与 Usage 分别使用实例独享的 MySQL，版本与摘要由 `database.lock` 统一指定。旧 AI 实例升级前先阅读 [SQLite 迁移步骤](ai.md#从-sqlite-升级)。

## 安装前

AI 和 Ayakaleaf 使用 GHCR 时，仍需在本机构建小型账号关联服务。构建容器需要能访问 Debian 软件源。网络较慢时，可在运行命令前用 `export CUBE_DEBIAN_MIRROR=mirrors.tuna.tsinghua.edu.cn` 指定可访问的 Debian 镜像站主机名。应同时提供 /debian 和 /debian-security。该设置只在构建关联服务时生效。

1. 准备独立内网域名，每个实例一个。目标机、管理端和使用者都要能解析该域名，目标机应解析到本机唯一的内网 IPv4。管理端看到的目标机源地址应与该地址相同。目标机须能访问门户、管理域名、Cube ID，管理端须能通过 HTTPS 和 SSH 访问业务机。Usage 采集还要求计算节点能通过 SSH 连接业务机。使用防火墙限定来源。
2. 准备匹配站点域名的完整 HTTPS 证书链和私钥，默认位于 `/etc/cube/tls/fullchain.pem`、`/etc/cube/tls/privkey.pem`。私钥只允许管理员读取。多个站点可以共用同一份覆盖相应域名的证书。配置中的 `ca` 用于校验管理端，与站点私钥分开保存。宿主机保留 SSH Ed25519 主机密钥，允许管理端使用限定命令的 root 公钥登录。
3. 预留系统盘空间，核对 `findmnt -T .`、`df -h .`。业务数据在 `data/`，冷备份在本实例 Toolkit 的 `backups/`。另留 Docker 镜像和源码空间。Ayakaleaf 需要支持 MongoDB 8 的 CPU，首次启动包含 MongoDB 单节点副本集初始化。
4. 用 root 安装基础命令。准备好 Debian、GitHub、GHCR、Docker Hub 访问条件。Docker 守护进程的代理单独配置。若已安装 Docker，确认能用 Compose v2。接收服务和采集转发账号从 50000–59999 分配可用 UID、GID，请核对与本地目录服务的编号规划。Toolkit 按需安装缺失的系统依赖，启用 Docker、Nginx 和 SSH。

按[环境准备](preparation.md)为这个实例单独检出 Toolkit。以下命令从该目录执行。

默认从 `versions.lock` 读取源码版本。预置离线源码时，把已核验的 Portal 放在 `runtime/src/Portal`，Usage 实例另需 `runtime/src/Usage`，无 Git 元数据的源码还需管理员在确认版本后创建空文件 `runtime/offline`。离线源码不会自动准备镜像或依赖。业务机固定内网地址和首次登记的管理地址，地址迁移、改域名和手工部署旧库迁入需要单独核对，独立 Overleaf 站点在首次准备或启动前使用 [bin/migrate](overleaf.md)。其他服务不自动接管已有目录。

## 接入和验收

在门户以超级管理员登记应用，选择接入配置下载 YAML，按凭据通过受保护渠道复制到对应 Toolkit 根目录，文件名为 `config.yaml`。切勿覆盖已在使用的实例配置。同机第二个实例使用另一份克隆和另一份配置。若 SSH 端口不是 22，在顶层填写整数 `ssh_port`，证书位置通过 `tls.certificate`、`tls.private_key` 指定。核对下载来源和门户地址，避免把令牌交给错误的服务器。

以下是新建空站的步骤。**已有独立 Overleaf 站点请在此处转到[迁移流程](overleaf.md#独立站首次迁入)**，先迁移再启动。

```sh
chmod 600 config.yaml
bin/check
bin/up
bin/status
```

`bin/prepare` 可单独准备依赖和镜像。门户接入令牌有效期为 20 分钟，可在准备后重新下载。接入串行处理，完成当前实例并在门户确认启用后再接入下一实例。健康回执成功后本地配置删除一次性令牌，保留部署记录和接入凭据。已领取配置后中途失败，可先查 `bin/up` 输出、Docker 和 systemd 日志，排除原因再执行 `bin/up`。已过期或丢失领取回包时，在门户取消原申请、重新签发同一实例的配置。取消不会清理目标机。

主机就绪后，按实例完成首次初始化，再在门户核对 UUID、来源地址和以下命令输出的主机公钥指纹，确认启用并等待策略生效。

```bash
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

- [Usage 初始化与节点采集](usage.md)
- [AI 初始化与调用验证](ai.md)
- [Overleaf 初始化与工程验证](overleaf.md)

## 在原目录更新版本

日常开关用 `bin/start` 和 `bin/stop`。升级时保留原实例目录、UUID、`runtime/state.json` 和门户凭据。核对目标版本对应的 Toolkit、版本锁和配置，安排停写窗口，再执行以下命令。

```sh
bin/plan
bin/up
bin/status
```

`bin/plan` 会列出本实例相关的变更，不启动容器。预构建应用在 `images.lock` 锁定完整镜像引用和源码提交，Ayakaleaf 与 Git Bridge 配套更新。使用 `build: true` 时改用 `versions.lock` 中的应用源码提交。Portal 接收程序和 Usage 部署脚本也使用 `versions.lock`。只改预构建镜像的标签、保留旧摘要，无法取得新镜像。证书内容、配置或 Web 部署脚本变化也会触发更新。

已有实例首次切换到带部署摘要的版本，或检测到变化时，`bin/up` 准备镜像、更新本实例服务、核对健康状态和实际镜像。即使原先停服，更新成功也会启动实例。没有变化时会启动已停止的服务并检查运行状态，Usage 另向门户核对来源。升级和增减来源分开执行，若两者都变更，升级成功后再执行一次 `bin/up`。

镜像准备失败时旧部署保持原样。应用更新失败时，工具尝试恢复原来生成的 Compose、应用配置、接收服务、站点配置和镜像，核对健康状态后仍以失败退出。原先停服的实例恢复核验后会再次停服。根目录目标配置、版本锁和外部证书文件保留当前内容，排除故障后可重试。若提示自动恢复未通过核验，先检查 `bin/status`、`bin/logs` 和冷备份，确认新旧版本的数据结构兼容性。

**自动恢复不撤销数据库迁移、业务写入和撤销记录。** MySQL、MongoDB 或 Redis 引擎镜像发生变化时，需另行安排数据迁移。涉及不可逆迁移时，升级前先验证冷备恢复手段并持续停写。若旧版无法读取新数据，保持停写，使用兼容版本或按冷备份离线恢复。进程被强制终止、断电或覆盖同一路径的外部证书时，自动恢复也可能无法完成。

## 维护、备份和回滚

| 命令 | 作用 |
| --- | --- |
| `bin/status`、`bin/logs` | 查看本项目服务、站点接收程序状态及近期日志 |
| `bin/stop`、`bin/start`、`bin/restart` | 停止或启动已登记的容器和接收程序。停止期间保留 Nginx 站点，入口可能返回 502 |
| `bin/backup` | 运行中的实例先停服，归档业务数据、密钥、配置和归属记录，再启动。安排停写窗口，把备份加密转存至独立位置 |
| `bin/upgrade` | 强制执行一次更新，备份需手动进行。常规升级用 `bin/up` 即可 |
| `bin/rollback` | 切回上次镜像并检查服务，Ayakaleaf 和 Git Bridge 成组切换。保留旧镜像缓存和相关源码，事先确认数据库结构向下兼容。回退后下次 `bin/up` 将重新核对并应用当前目标版本 |
| `bin/build` | 用锁定源码在本机构建并部署。需要 Buildx 和相应依赖源，Ayakaleaf 还需 Node.js 24、Corepack、Java 21 和 Maven。此后希望继续本地构建时在配置顶层指定 `build: true` |

默认应用镜像按 `images.lock` 中的 GHCR 索引摘要选择本机架构。绑定服务从 Portal 源码构建。数据库镜像由部署配置单独指定。不要在升级期间轮换凭据、改变采集范围或手动修改生成的 Compose 文件。镜像回滚不会还原数据库、旧版部署程序或业务写入。冷备归档含敏感信息，恢复到新目录或新机器时原文件系统标识和主机密钥可能已变，需离线核对数据与 IAM 身份。不可用旧状态覆盖另一个实例，也不要通过手改所有权记录绕过核验。

## 业务容器名称

容器名格式为 `cube-应用类型-完整实例UUID-组件`。同机运行多个同类站点时，先在门户核对完整 UUID，再执行维护命令。

| 应用类型 | 组件 |
| --- | --- |
| ai | web、mysql、bindings |
| usage | web、mysql |
| ayakaleaf | web、mongo、redis、git-bridge、bindings |

本地构建的镜像仓库名也包含应用类型和 UUID。预构建镜像继续使用 images.lock 中的组织镜像名和摘要。Compose 项目名仍为 `cube-<UUID>`，内部服务名、网络、目录和身份标识保持不变。使用现有目录升级时，执行 `bin/plan` 核对后运行 `bin/up`，请在执行更新之前手动备份。首次切换会重建容器，需安排停机窗口。更新直接引用容器名称的监控和备份脚本，建议按标签查找。

```bash
uuid=$(python3 -c 'import json; print(json.load(open("runtime/state.json"))["identity"]["instance"])')
docker ps -a --filter "label=org.cube.instance=$uuid" --format '{{.Names}} {{.Status}}'
```

## 策略接收与证书续期

管理机经固定 IPv4 向站点 HTTPS 入口推送策略。Nginx 校验来源后转入本实例的 `/run/cube-edge-<站点标识>/snapshot.sock`。接收服务核对令牌和实例，写入快照并返回摘要。查询和退出接口使用各自的套接字。应用容器无权挂载策略写入口。

站点证书续期时，先确认证书覆盖原域名，私钥与证书匹配，且新链受调用方信任。替换原路径下的完整链和私钥，保持私钥仅 root 可读。执行 `nginx -t && systemctl reload nginx`，再在门户核对策略回执。仅内容变更不会触发版本升级，cube-edge 不读取站点私钥。若更换 CA，须提前更新所有调用端的信任链，包括 Overleaf 容器访问站点状态适配器时使用的 CA。单独更新管理机的信任不能保证业务回调成功。

启用 IPv6 时，外层用户入口按可用地址族监听。HTTP/3 还需要支持 QUIC 的 Nginx 和 UDP 443。分别用 `curl -4 --http2`、`curl -6 --http2` 和支持 HTTP/3 的 `curl -6 --http3-only` 检查登录页，核对响应码与协议。管理机地址和内部回调仍使用 IPv4。
