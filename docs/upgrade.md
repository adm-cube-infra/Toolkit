# 版本选择与升级

[部署总览](../Deploy.md) · [命令速查](commands.md) · [故障排查](troubleshooting.md)

## 选择发行版本

首次接管独立 Overleaf 时先按[独立站迁入](overleaf.md#独立站首次迁入)执行 `bin/migrate`。已经受管的站点照常升级，原有 MongoDB 鉴权配置保留。

Overleaf 使用锁定的 [Ayakaleaf-toolkit](https://github.com/adm-cube-infra/Ayakaleaf-toolkit)，内层目录为 `data/ayakaleaf-toolkit/`。从原平铺布局升级时，先在**旧版本**执行 `bin/backup`、`bin/stop`，再切换外层版本。详见[内层配置、Logo 和 HTTP/3](overleaf.md#overleaf-的内层-toolkit)。

## RC16 同名重发

当前锁摘要前缀为 `e0697d6a1d73`。本版保留 BMC 域名登记修复，更新 Portal 的接入测试，并同步八个组件的源码版本。AI、Usage、Ayakaleaf 的源码检出提交比镜像构建提交多一份部署文档更新。镜像校验使用 `images.lock` 内的实际构建提交。数据库和业务镜像摘要不变。

新克隆可直接选版。已检出 RC16 的目录先运行 `bin/version`。如果显示 `0915ee6ad75f` 或 `ba3444faa9d8`，在各自目录执行下方命令。命令仅移除匹配已知旧版签名对象的本地标签。当前在役版本在完成升级后才会变化。

```bash
set -e
ref=refs/tags/v0.1.0-rc.16
old=$(git rev-parse --verify -q "$ref" || true)
case "$old" in
    6b0f09c7c3d0c4f06592c46dfdec2671520890ee|1ac37a459281f544cd05c1ce4b9beb7751de7d86)
        git update-ref -d "$ref" "$old" ;;
esac
bin/select-version v0.1.0-rc.16
bin/version
bin/plan
```

核对目标锁摘要和实际变更计划。源码锁变化可能触发组件重新部署，先手动冷备并安排维护窗口。从首版升级且存在 BMC 待生效策略时，先更新管理机，核对原版本回执和 RADIUS 健康状态。无需删除设备或更换密钥。

## 常规升级顺序

本手册对应的发行版本为 `v0.1.0-rc.16`。升级前安排维护窗口，按恢复指南手动冷备。建议顺序如下。

1. 在每份 Toolkit 目录中选择同一候选版。管理端先执行 `bin/plan`、`bin/up`，检查认证和门户。
2. 在 Usage 所在主机运行 `bin/plan` 和 `bin/up` 完成数据库迁移，检查历史报表和节点来源。旧采集器可以继续写入旧格式。请勿先启用新版采集器。
3. 需要更新节点组件时，先按[节点更新要求](compute.md#在役更新)完成门户维护操作，再逐台运行 `bin/plan`、`bin/up`，有台账的节点另执行 `bin/collect`。等满一个统计周期后检查报表、采集健康和队列。新版把有效全零的用户观测合并记录，保留质量和覆盖时长。回退到不支持覆盖表的旧 Web 会漏读这部分数据，跨版本恢复应使用配套冷备。
4. AI、Overleaf 在各自目录执行 `bin/plan`、`bin/up`。核对各容器的日志轮转。AI 运行日志默认按 14 天、512 MiB 清理，历史用量和账单保留。

从 RC4 开始，每份 Toolkit 的持久业务数据位于本目录的 `data/`。早于 RC4 的目录布局请重新部署。RC4 至 RC7 的 Overleaf 平铺目录按 [Web 升级说明](overleaf.md#overleaf-的内层-toolkit) 处理。正式发布待实际部署后确认。当前 `stable` 没有可选版本。已记录旧 `v0.1.0` 的实验机不能原地降级到候选版，请使用全新实验机。

公网反代模板已修复原生管理后台跳转携带回源端口的问题。已有站点需按 [Portal 公网反代说明](https://github.com/adm-cube-infra/Portal/blob/main/Deploy.md#公网反代与发布)更新 Nginx 公网站点并重载。每个发行标签固定一套脚本、源码提交和镜像锁。根目录的 `version` 随 Git 标签切换，`config.yaml` 的 `version: 1` 仅描述配置格式。请勿手动改动版本文件来升级。

在可信的独立 Toolkit Git 目录中，以 root 运行以下命令。目标机需要 Git、Python 3 和 `gpgv`。新管理机可先选择版本，再执行 `bin/init` 和编辑配置。已有实例保留原配置和运行目录。

```bash
bin/version
bin/select-version v0.1.0-rc.16
```

也可把参数换成 `latest` 选择最新版本（含候选版），或用 `stable` 仅选择正式版。没有匹配标签就停止。版本按主、次、补丁和候选序号的数值排序，同号正式版优先。建议先在管理机确定完整标签，再在其他实例选择相同标签。

工具从 origin 拉取对应标签，使用切换前目录中的 `release-key.asc` 和 `gpgv` 核对签名，检查版本文件和三份锁文件，再切换到该提交。首次获取 Toolkit 必须使用可信渠道。发布公钥指纹为 `706041A2F77B0B27F556BD18E36F9B26ADE267B7`。本地已跟踪的文件有改动时先处理差异。切换后处于分离 HEAD，后续仍用 `bin/select-version` 选版。要重新跟随开发分支时显式执行 `git switch main` 和 `git pull --ff-only`。

选择版本不会操作服务。已有实例还需执行以下命令。

```bash
bin/plan
bin/up
bin/version
bin/status
```

`bin/version` 分列目标版本和上次成功应用的版本，附三份锁文件的联合摘要前 12 位。摘要便于对照本地修改，签名核验发生在选版时。旧实例首次运行会显示未记录，成功执行 `bin/up` 后补记。只有发行元数据变化时，核验服务并更新记录即可。在役实例拒绝切换到更低版本，选择旧版测试请使用干净目录和隔离数据。

## 在原目录升级

以下示例适用于仍跟随 main 的目录。已切换到发行标签时省略 Git 拉取步骤。在各实例自己的 Toolkit 目录操作，保留 `config.yaml`、`runtime/` 和数据目录。首次从旧版切换时，先完成一次原配置下的更新，建立版本记录。管理机须已使用 UUID 容器命名。日常启停仍用 `bin/start`、`bin/stop` 和 `bin/restart`。

```bash
git pull --ff-only
bin/plan
bin/up
bin/status
```

- `config.yaml` 的 `version: 1` 表示配置格式。部署版本随 Toolkit 中的 `versions.lock`、`images.lock`、`database.lock` 和部署脚本更新。普通升级无需改配置格式版本，也不要重新执行 `bin/init`。若自行选版，源码填完整提交，镜像同时锁定标签、摘要和构建提交。自行修改锁文件后须先处理与上游更新的差异。
- `bin/plan` 显示本实例相关的提交、镜像和配置变化。它可能读取门户状态或填充源码缓存，不停止服务。预览与执行之间如有变化，以执行时检查为准。避免多人同时修改部署目录。
- 先升级管理机，待健康检查通过后逐个升级业务实例和计算节点。计算节点软件更新需先在门户点 **进入维护** 和 **更新组件**，升级后确认启用。初次接入仍按原流程下载配置。
- 有版本变化时安排维护窗口。管理员先手动备份并核验归档，更新通过后记录新版本。相同版本重复运行只启动和检查，Usage 还会同步采集来源。升级与来源同时变化时，请在升级成功后再运行一次 `bin/up`。
- 自动恢复仅覆盖组件能够验证的范围。需要数据库降级、主机恢复或跨版本身份迁移时，按组件指南处理。冷备份包含敏感信息，原部署目录以外的 HTTPS 私钥、外部数据库和用户文件须单独备份。

## 各组件更新范围

- [管理端及数据库迁移](management.md#在役管理机升级)
- [计算节点与接入包](compute.md#在役更新)
- [业务实例与镜像回滚](web.md#在原目录更新版本)

## RC16 管理端复核

管理端升级会增加登录来源与版本字段，并更新网页模板和邮件找回流程。历史会话缺少的设备信息不会补填。先检查 SMTP 和现有找回流程，已有自建找回流程的站点需先人工核对。

首次安装会配置同页登录。由旧版升级时，请在维护窗口核对登录页面。若仍分两步，先确认原引导令牌有效、默认登录流程没有自定义绑定。由管理机 root 执行以下命令应用品牌和登录设置。脚本可能重启认证服务，保留本地管理终端。

```bash
cd /root/lab
( set -a; . ./site; . ./auth/.env; set +a; python3 cube-sso/bootstrap/brand.py )
```

原引导令牌已撤销或流程已定制时，保留现状，在 authentik 管理后台核对识别阶段的密码阶段绑定。按[管理端登录核对](management.md#登录与找回密码)检查验证方式和邮件找回，再恢复对外访问。
