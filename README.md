# Cube Toolkit

[手动冷备与重装恢复](Recovery.md) · 更新不会自动生成冷备份。

[选择发行版本](#选择发行版本) · [在原目录升级](#在原目录升级)

管理员在每台目标机本地执行部署。每个实例使用一份独立检出的 Toolkit，目录、配置和运行记录一一对应。同一业务机可以有多个 Usage、Cube AI 或 Ayakaleaf，各自拥有数据库、凭据和 Compose 项目。门户负责登记、授权和核对接入结果。

## 从哪里开始

| 场景 | 入口 | 完成标志 |
| --- | --- | --- |
| 第一台管理机 | [管理端指南](Management.md) | Cube ID 可登录、门户和管理节点在线，具备接入能力 |
| 已有或新增的计算节点 | [计算节点指南](Compute.md) | 管理员已核对主机指纹、确认启用并验证真实 SSH 登录 |
| Web 业务实例 | [Web 指南](Web.md) | 门户收到健康回执，管理员确认，用户通过 SSO 打开应用 |
| BMC、通用 OIDC 或手工部署 | [平台指南](https://github.com/adm-cube-infra/Docs) | BMC 固件和第三方客户端由管理员手工配置 |

目标系统为 Debian 13，支持 AMD64 和 ARM64。以下命令均以 root 在对应机器执行。使用真实站点域名并预先配置 DNS、时间同步和 HTTPS。私钥只保存在目标机。不要把配置、安装记录、备份、数据库或离线凭据提交到 Git。

```bash
apt-get update
apt-get install -y git ca-certificates
umask 077
git clone https://github.com/adm-cube-infra/Toolkit.git /root/cube-management
cd /root/cube-management
bin/init
editor config.yaml
bin/up
```

后续每个业务实例使用新的目录。超级管理员先在门户登记，点击 **下载 config.yaml**，通过已核对身份的安全通道复制到该目录。配置采用 YAML 兼容的 JSON 格式，含一次性凭据。下例假设已将文件安全复制到目标机的 /root/config.yaml。

```bash
umask 077
git clone https://github.com/adm-cube-infra/Toolkit.git /root/cube-usage-1
cd /root/cube-usage-1
mv /root/config.yaml ./config.yaml
bin/up
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

对照门户显示的站点、完整 UUID 和主机指纹，再确认启用。妥善删除浏览器下载副本。成功接入后，目标机配置中的一次性令牌自动清除。请保留整个部署目录和实例数据。仅凭 UUID 无法恢复身份。

## 运维命令

| 命令 | 作用与范围 |
| --- | --- |
| bin/init | 生成管理端配置，拒绝覆盖已有文件 |
| bin/check、bin/prepare | 检查配置和环境、准备依赖及镜像。首次准备可能安装系统软件，不能代替备份 |
| bin/plan | 预览首装、恢复或更新范围 |
| bin/up | 依据当前配置和版本锁安装、更新、启动或恢复实例 |
| bin/collect | 计算节点读取已确认的台账来源，更新采集服务 |
| bin/status、bin/logs | 查看本机组件状态、日志 |
| bin/stop、bin/start、bin/restart | 操作本实例服务，保留数据。停服务不能替代门户撤权 |
| bin/restore | 在同版本的空白 Toolkit 中校验或恢复归档，详情见[换机流程](Recovery.md) |
| bin/backup | 在 backups 中生成包含敏感数据的本机 tar 备份。运行中的实例会短暂停止并尝试重新启动。请复制到加密的独立存储 |
| bin/build | Web 实例本地构建并应用源码镜像，详见 Web 指南 |
| bin/upgrade、bin/rollback | upgrade 强制走更新流程。rollback 只对 Web 实例切回上一套镜像，数据库须单独核对 |
| bin/remove | 按实例卸载，保留数据和恢复材料。业务实例与计算节点须先在门户停用 |
| bin/purge | Web 实例卸载后核对归属并要求输入 DELETE 与完整 UUID，清除数据、本地配置和运行记录。保留 backups、宿主机软件和预置 HTTPS 文件 |

## 容器日志轮转

Toolkit 为管理端认证服务、LDAP、可选的 BMC RADIUS 和各 Web 实例的所有容器（含数据库、缓存和辅助服务）逐个设置 Docker `json-file` 日志驱动。每个容器的标准输出和标准错误按 `max-size=50m` 轮转，`max-file=5` 包含当前文件。此设置不修改主机 Docker 默认值，也不管理应用自行写入的文件或 systemd 日志。

旧实例按下文升级，Compose 会重建配置变化的容器。仅重启旧容器不会应用新设置。升级前如需保留旧日志，请先导出。升级后可逐个核对，停用的 RADIUS 也可检查。

```bash
read -r -p '容器名或 ID  ' container
docker inspect --format '{{json .HostConfig.LogConfig}}' "$container"
```

## 选择发行版本

Overleaf 使用锁定的 [Ayakaleaf-toolkit](https://github.com/adm-cube-infra/Ayakaleaf-toolkit)，内层目录为 `data/ayakaleaf-toolkit/`。从原平铺布局升级时，先在**旧版本**执行 `bin/backup`、`bin/stop`，再切换外层版本。详见[内层配置、Logo 和 HTTP/3](Web.md#overleaf-的内层-toolkit)。

当前源码版本为 `v0.1.0-rc.8`。升级前安排维护窗口，按恢复指南手动冷备。建议顺序如下。

1. 在每份 Toolkit 目录中选择同一候选版。管理端先执行 `bin/plan`、`bin/up`，检查认证和门户。
2. 在 Usage 所在主机运行 `bin/plan` 和 `bin/up` 完成数据库迁移，检查历史报表和节点来源。旧采集器可以继续写入旧格式。请勿先启用新版采集器。
3. 各计算节点依次运行 `bin/plan`、`bin/up`，有台账的节点另执行 `bin/collect`。等满一个统计周期后检查报表、采集健康和队列。新版把有效全零的用户观测合并记录，保留质量和覆盖时长。回退到不支持覆盖表的旧 Web 会漏读这部分数据，跨版本恢复应使用配套冷备。
4. AI、Overleaf 在各自目录执行 `bin/plan`、`bin/up`。核对各容器的日志轮转。AI 运行日志默认按 14 天、512 MiB 清理，历史用量和账单保留。

从 RC4 开始，每份 Toolkit 的持久业务数据位于本目录的 `data/`。早于 RC4 的目录布局请重新部署。RC4 至 RC7 的 Overleaf 平铺目录按 [Web 升级说明](Web.md#overleaf-的内层-toolkit) 处理。正式发布待实际部署后确认。当前 `stable` 没有可选版本。已记录旧 `v0.1.0` 的实验机不能原地降级到候选版，请使用全新实验机。

公网反代模板已修复原生管理后台跳转携带回源端口的问题。已有站点需按 [Portal 公网反代说明](https://github.com/adm-cube-infra/Portal/blob/main/Deploy.md#公网反代与发布)更新 Nginx 公网站点并重载。每个发行标签固定一套脚本、源码提交和镜像锁。根目录的 `version` 随 Git 标签切换，`config.yaml` 的 `version: 1` 仅描述配置格式。请勿手动改动版本文件来升级。

在可信的独立 Toolkit Git 目录中，以 root 运行以下命令。目标机需要 Git、Python 3 和 `gpgv`。新管理机可先选择版本，再执行 `bin/init` 和编辑配置。已有实例保留原配置和运行目录。

```bash
bin/version
bin/select-version v0.1.0-rc.8
```

也可把参数换成 `latest` 选择最新版本（含候选版），或用 `stable` 仅选择正式版。没有匹配标签就停止。版本按主、次、补丁和候选序号的数值排序，同号正式版优先。建议先在管理机确定完整标签，再在其他实例选择相同标签。

工具从 origin 拉取对应标签，使用切换前目录中的 `release-key.asc` 和 `gpgv` 核对签名，检查版本文件和两份锁文件，再切换到该提交。首次获取 Toolkit 必须使用可信渠道。发布公钥指纹为 `706041A2F77B0B27F556BD18E36F9B26ADE267B7`。本地已跟踪的文件有改动时先处理差异。切换后处于分离 HEAD，后续仍用 `bin/select-version` 选版。要重新跟随开发分支时显式执行 `git switch main` 和 `git pull --ff-only`。

选择版本不会操作服务。已有实例还需执行以下命令。

```bash
bin/plan
bin/up
bin/version
bin/status
```

`bin/version` 分列目标版本和上次成功应用的版本，附两份锁文件的联合摘要前 12 位。摘要便于对照本地修改，签名核验发生在选版时。旧实例首次运行会显示未记录，成功执行 `bin/up` 后补记。只有发行元数据变化时，核验服务并更新记录即可。在役实例拒绝切换到更低版本，选择旧版测试请使用干净目录和隔离数据。

## 在原目录升级

以下示例适用于仍跟随 main 的目录。已切换到发行标签时省略 Git 拉取步骤。在各实例自己的 Toolkit 目录操作，保留 `config.yaml`、`runtime/` 和数据目录。首次从旧版切换时，先完成一次原配置下的更新，建立版本记录。管理机须已使用 UUID 容器命名。日常启停仍用 `bin/start`、`bin/stop` 和 `bin/restart`。

```bash
git pull --ff-only
bin/plan
bin/up
bin/status
```

- `config.yaml` 的 `version: 1` 表示配置格式。部署版本随 Toolkit 中的 `versions.lock`、`images.lock` 和部署脚本更新。普通升级无需改配置格式版本，也不要重新执行 `bin/init`。若自行选版，源码填完整提交，镜像同时锁定标签、摘要和构建提交。自行修改锁文件后须先处理与上游更新的差异。
- `bin/plan` 显示本实例相关的提交、镜像和配置变化。它可能读取门户状态或填充源码缓存，不停止服务。预览与执行之间如有变化，以执行时检查为准。避免多人同时修改部署目录。
- 先升级管理机，待健康检查通过后逐个升级业务实例和计算节点。计算节点软件更新需先在门户点 **进入维护** 和 **更新组件**，升级后确认启用。初次接入仍按原流程下载配置。
- 有版本变化时安排维护窗口。管理员先手动备份并核验归档，更新通过后记录新版本。相同版本重复运行只启动和检查，Usage 还会同步采集来源。升级与来源同时变化时，请在升级成功后再运行一次 `bin/up`。
- 自动恢复仅覆盖组件能够验证的范围。需要数据库降级、主机恢复或跨版本身份迁移时，按组件指南处理。冷备份包含敏感信息，原部署目录以外的 HTTPS 私钥、外部数据库和用户文件须单独备份。

## 版本与归属

- [versions.lock](versions.lock) 锁定组件源码提交。[images.lock](images.lock) 锁定多架构镜像及构建提交。默认从 Git 和 GHCR 获取，升级前检查差异，禁止把分支头当成已验收版本。
- 本机同一时间只运行一条 Toolkit 管理命令。运行状态在 runtime/state.json，业务数据在当前 Toolkit 的 data/。先用 findmnt -T . 核对系统盘和容量。安装目录和数据目录不要使用符号链接或嵌套挂载。
- 取消接入、强制解除、永久注销都不会远程清理机器。卸载后恢复须保留原凭据和主机密钥，重新下载同一实例的配置。永久注销会封存 UUID，确认不再恢复原身份后再执行。
- 备份与回滚有不同用途。灾难恢复请核验主机、数据、凭据和外部配置，切勿把数据库直接覆盖到正在运行的实例，也不要手改归属记录。
