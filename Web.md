# Web 业务机部署与维护

[手动冷备与重装恢复](Recovery.md) · 更新不会自动生成冷备份。

适用于 Debian 13 的 AMD64、ARM64 主机。AI、Usage、Ayakaleaf 分别使用配置中的 `ai`、`usage`、`overleaf`。本页供负责目标机和门户的管理员使用。

## 安装前

AI 和 Ayakaleaf 使用 GHCR 时，仍需在本机构建小型账号关联服务。构建容器需要能访问 Debian 软件源。网络较慢时，可在运行命令前用 `export CUBE_DEBIAN_MIRROR=mirrors.tuna.tsinghua.edu.cn` 指定可访问的 Debian 镜像站主机名。应同时提供 /debian 和 /debian-security。该设置只在构建关联服务时生效。

1. 准备独立内网域名，每个实例一个。目标机、管理端和使用者都要能解析该域名，目标机应解析到本机唯一的内网 IPv4。管理端看到的目标机源地址应与该地址相同。目标机须能访问门户、管理域名、Cube ID，管理端须能通过 HTTPS 和 SSH 访问业务机。Usage 采集还要求计算节点能通过 SSH 连接业务机。使用防火墙限定来源。
2. 准备匹配站点域名的完整 HTTPS 证书链和私钥，默认位于 `/etc/cube/tls/fullchain.pem`、`/etc/cube/tls/privkey.pem`。私钥只允许管理员读取。多个站点可以共用同一份覆盖相应域名的证书。配置中的 `ca` 用于校验管理端，与站点私钥分开保存。宿主机保留 SSH Ed25519 主机密钥，允许管理端使用限定命令的 root 公钥登录。
3. 预留系统盘空间，核对 `findmnt -T .`、`df -h .`。业务数据在 `data/`，冷备份在本实例 Toolkit 的 `backups/`。另留 Docker 镜像和源码空间。Ayakaleaf 需要支持 MongoDB 8 的 CPU，首次启动包含 MongoDB 单节点副本集初始化。
4. 用 root 安装基础命令。准备好 Debian、GitHub、GHCR、Docker Hub 访问条件。Docker 守护进程的代理单独配置。若已安装 Docker，确认能用 Compose v2。接收服务和采集转发账号从 50000–59999 分配可用 UID、GID，请核对与本地目录服务的编号规划。Toolkit 按需安装缺失的系统依赖，启用 Docker、Nginx 和 SSH。

```sh
apt-get update
apt-get install -y git ca-certificates python3 python3-yaml openssl openssh-server
umask 077
git clone https://github.com/adm-cube-infra/Toolkit.git /opt/cube-usage-a
cd /opt/cube-usage-a
```

默认从 `versions.lock` 读取源码版本。预置离线源码时，把已核验的 Portal 放在 `runtime/src/Portal`，Usage 实例另需 `runtime/src/Usage`，无 Git 元数据的源码还需管理员在确认版本后创建空文件 `runtime/offline`。离线源码不会自动准备镜像或依赖。业务机固定内网地址和首次登记的管理地址，地址迁移、改域名和手工部署旧库迁入需要单独核对，Toolkit 不接管已存在的部署。

## 接入和验收

在门户以超级管理员登记应用，选择接入配置下载 YAML，按凭据通过受保护渠道复制到对应 Toolkit 根目录，文件名为 `config.yaml`。同机第二个实例使用另一份克隆和另一份配置。若 SSH 端口不是 22，在顶层填写整数 `ssh_port`，证书位置通过 `tls.certificate`、`tls.private_key` 指定。核对下载来源和门户地址，避免把令牌交给错误的服务器。

```sh
chmod 600 config.yaml
bin/check
bin/up
bin/status
```

`bin/prepare` 可单独准备依赖和镜像。门户令牌有效期有限，可在准备后重新下载。接入串行处理，完成当前实例并在门户确认启用后再接入下一实例。健康回执成功后本地配置删除一次性令牌，保留部署记录和接入凭据。已领取配置后中途失败，可先查 `bin/up` 输出、Docker 和 systemd 日志，排除原因再执行 `bin/up`。已过期或丢失领取回包时，在门户取消原申请、重新签发同一实例的配置。取消不会清理目标机。

- AI 使用独立 SQLite。初次安装期间限制站点仅管理员可访问，打开 `/setup` 设置独立恢复管理员和强密码，检查站点地址、Cube ID 和公开注册设置。在门户启用并授权后验证 `/sign-in?via=cube`，另用无权限账号检查拒绝访问。
- Usage 使用独立 MySQL。首次初始化生成本地恢复口令，保存在 `data/app/recovery`。限制该文件权限，交接到密码保管系统。核对报表来源、用户权限、采集最近时间和实时数据。
- Ayakaleaf 同时部署 Web、Git Bridge、MongoDB、Redis。先限制管理员来源，完成首位管理员配置。授权后用 `/oidc/login` 登录，创建并保存项目，生成 Git Token 并用 `git ls-remote` 验证。沙箱 TeX Live 镜像、外网 Tunnel 和 Access 另行部署。

## Overleaf 的内层 Toolkit

外层按 `versions.lock` 准备 Ayakaleaf-toolkit，在 `data/ayakaleaf-toolkit/` 安装原生命令、编排模板和说明。首次 `bin/up` 调用内层 `bin/init`。共享的 `images.lock` 以外层为准，实际镜像由生成的 Compose 覆盖文件指定。门户接入、实例 UUID、Nginx、数据库鉴权、日志轮转和账号关联由外层管理。

从旧平铺目录首次切换时，在**更新代码前**用原版执行 `bin/backup` 和 `bin/stop`，核对冷备后再更新外层并运行 `bin/up`。旧数据目录在同一文件系统内移动。原有 Redis 实例保留 RDB，新装实例启用 AOF。不要提前创建内层目录。原版冷备需搭配原版工具恢复。

日常启停、更新、卸载、备份和恢复从外层执行，确保边缘服务与门户状态同步。可以进入内层查看原生日志、容器和诊断结果。

```sh
cd data/ayakaleaf-toolkit
bin/docker-compose ps
bin/logs -n 50 web clsi
bin/doctor
```

站点名称、SMTP、模板等写入内层 `config/variables.env`，只允许管理员读取。修改后回到外层运行 `bin/plan`、`bin/up`。先确认生效再备份。认证、数据库等托管参数优先。避免编辑 `overleaf.rc`、`version`、`docker-compose.override.yml`、`bin/` 和 `lib/`，外层会校验这些文件。内层 `MONGO_ENABLED=false` 关闭的是默认无密码初始化，带鉴权的 MongoDB 仍由同一个项目运行。

默认未挂载 Docker Socket。需要隔离编译时，先在内层 `config/variables.env` 配好 `TEX_LIVE_DOCKER_IMAGE` 和 `ALL_TEX_LIVE_DOCKER_IMAGES`，确认镜像支持目标架构，再在外层 `config.yaml` 顶层设置 `sandboxed_compiles: true` 并运行 `bin/up`。此选项向 Web 容器提供宿主机 Docker 控制权限，请先核对受信任的镜像和主机隔离要求。

### Overleaf 的 Nginx 与 Logo

默认启用 HTTP/2。普通上传的请求体上限是 100 MiB，Git 为 256 MiB。连接上游最多等待 60 秒，代理读写和向客户端发送数据的相邻两次操作最多间隔 900 秒。内部快照与账号关联接口分别保留 16 MiB 和 64 KiB 限制。应用本身及前置代理还可能有更小的限制。

导航栏默认从同一站点的 `/logo` 加载随包提供的 PNG。自定义图片请放到 `data/ayakaleaf-toolkit/config/logo.png`，大小不超过 4 MiB，不能使用软链接。外层执行 `bin/plan`、`bin/up` 后，Nginx 只提供该实例的图片副本，不开放配置目录。删除自定义文件再执行 `bin/up` 可恢复内置图片。若 `variables.env` 已指定其他图片地址，保留该设置，使用本站图片时可改为 `OVERLEAF_HEADER_IMAGE_URL=/logo`。

需要 HTTP/3 时，在外层 `config.yaml` 顶层加上 `http3: true`，确认 Nginx 支持 HTTP/3 且 UDP 443 可达，然后运行 `bin/up`。默认关闭，关闭时设为 `false` 或移除该字段后重新执行 `bin/up`。TCP 443 和 HTTP/2 保持可用。使用支持对应协议的 curl 从客户端核对直连站点。

```sh
curl --http2 -fsS -o /dev/null -w '%{http_version} %{http_code}\n' https://overleaf.example.org/logo
curl --http3-only -fsS -o /dev/null -w '%{http_version} %{http_code}\n' https://overleaf.example.org/logo
```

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

## 增减 Usage 采集源

1. 在门户完成 Compute 登记、启用，再把计算节点加入该 Usage 实例的来源范围。选择全部节点时，新增 Compute 后也要手动同步。
2. 在对应 Usage 实例目录执行 `bin/up`。Toolkit 按门户清单核对每个节点的 UUID、地址和凭据。有变化时配置独立 SSH 转发账号和数据库凭据，无变化时跳过数据库初始化和来源重配。移出范围时关闭相应转发和采集写入，历史数据保留。范围或节点凭据在执行中变化时重新执行此步。
3. 在受影响计算节点的 Compute Toolkit 目录执行 `bin/collect`，核对服务状态。计算节点连接同机多套 Usage 时，各套使用独立 SSH 转发和本地采集状态。移除 Usage 后也应在计算节点重新执行 `bin/collect`。
4. 在对应站点检查监控时间及下一批历史数据。仅有登录页面或进程在线不能证明数据已入库。无 GPU 或采集失败时，未知利用率应保留为空。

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

## 移除、保留数据恢复和清除

先在门户停用目标实例并等待策略生效，在对应目录执行 `bin/remove`。工具核对实例、实际容器挂载、专属网络和系统资源，清理本实例服务并向门户回执。主机共享软件、镜像、证书及其他实例保留。若故障中断，确认故障原因后重试。机器损坏时可在门户强制解除，原机上的容器和数据仍需单独处理。

要在原机恢复，保留完整 Toolkit 目录、`runtime/state.json`、原业务目录和 SSH 主机密钥。在门户对**同一实例 UUID** 重新签发配置，替换原 `config.yaml`，核对证书与 SSH 端口，执行 `bin/up`，收到健康回执后重新确认启用。Usage 还需在计算节点重新同步采集。验证原项目、账号和历史报表，再确认同机其他实例正常。

永久删除前先验证备份和实际路径。仅在已正常移除的目标目录执行 `bin/purge`，核对显示的目录，依次输入 `DELETE` 和完整实例 UUID。清除会删除该实例数据、凭据、配置和运行状态，保留冷备份。路径、容器、挂载或密钥不符时停止处理，先查明归属。

Usage 移除采集账号时先撤销该账号的授权密钥，再等待专属 SSH 连接和系统会话释放账号，最多等待 60 秒。若仍有进程占用，工具会停止清理。核对账号、目录和进程后，回到原目录重试 bin/remove。不要强制删除用户或批量结束同 UID 进程。

## 业务容器名称

容器名格式为 `cube-应用类型-完整实例UUID-组件`。同机运行多个同类站点时，先在门户核对完整 UUID，再执行维护命令。

| 应用类型 | 组件 |
| --- | --- |
| ai | web、bindings |
| usage | web、mysql |
| ayakaleaf | web、mongo、redis、git-bridge、bindings |

本地构建的镜像仓库名也包含应用类型和 UUID。预构建镜像继续使用 images.lock 中的组织镜像名和摘要。Compose 项目名仍为 `cube-<UUID>`，内部服务名、网络、目录和身份标识保持不变。使用现有目录升级时，执行 `bin/plan` 核对后运行 `bin/up`，请在执行更新之前手动备份。首次切换会重建容器，需安排停机窗口。更新直接引用容器名称的监控和备份脚本，建议按标签查找。

```bash
uuid=$(python3 -c 'import json; print(json.load(open("runtime/state.json"))["identity"]["instance"])')
docker ps -a --filter "label=org.cube.instance=$uuid" --format '{{.Names}} {{.Status}}'
```
