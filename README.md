# Cube Toolkit

[从零部署](Deploy.md) · [命令速查](docs/commands.md) · [配置参考](docs/configuration.md) · [故障排查](docs/troubleshooting.md)

管理员在目标机执行部署，门户管理实例登记、权限和回执。管理端在同一套工具中运行 SSO、Portal 和管理节点 SSH，按需启用 BMC。每台计算节点和每个 Web 实例各用一个独立目录。

| 任务 | 手册 |
|---|---|
| 规划主机、网络、证书和发行版 | [环境准备](docs/preparation.md) · [源码锁](versions.lock) · [镜像锁](images.lock) · [数据库锁](database.lock) |
| 建立身份服务 | [管理端](docs/management.md) · [BMC](docs/bmc.md) |
| 接入现有或新服务器 | [Compute](docs/compute.md) · [Usage](docs/usage.md) |
| 安装独立域名的站点 | [Web 公共步骤](docs/web.md) · [AI](docs/ai.md) · [Overleaf](docs/overleaf.md) |
| 接管独立 Overleaf | [停机、bin/migrate、首次启动与回退](docs/overleaf.md#独立站首次迁入) |
| 日常维护和换机 | [升级与回滚](docs/upgrade.md) · [冷备与恢复](docs/backup-restore.md) · [卸载与注销](docs/removal.md) |

软件更新不会自动生成冷备。升级或换机前，请保留同一维护窗口内的归档、原工具提交、镜像和外部凭据。门户操作、身份关联与权限管理见[平台文档](https://github.com/adm-cube-infra/Docs)。

## 组件手册

以下仓库各自提供安装、配置和构建说明。若选择直接运维组件，可从这里进入。已由本工具管理的实例请沿用上方生命周期手册，避免两套流程同时改写同一服务。

| 服务 | 仓库及手动部署手册 |
|---|---|
| SSO | [SSO · main](https://github.com/adm-cube-infra/SSO/blob/main/Deploy.md) |
| Portal | [Portal · main](https://github.com/adm-cube-infra/Portal/blob/main/Deploy.md) |
| Compute | [Compute · main](https://github.com/adm-cube-infra/Compute/blob/main/Deploy.md) |
| BMC | [BMC · main](https://github.com/adm-cube-infra/BMC/blob/main/Deploy.md) |
| Usage | [Usage · cube-main](https://github.com/adm-cube-infra/Usage/blob/cube-main/Deploy.md) |
| AI | [AI · main](https://github.com/adm-cube-infra/AI/blob/main/Deploy.md) |
| Ayakaleaf | [Ayakaleaf · cube-server-pro](https://github.com/adm-cube-infra/Ayakaleaf/blob/cube-server-pro/Deploy.md) |
| Ayakaleaf-toolkit | [Ayakaleaf-toolkit · master](https://github.com/adm-cube-infra/Ayakaleaf-toolkit/blob/master/Deploy.md) |
| Ayakaleaf-texlive-full | [Ayakaleaf-texlive-full · main](https://github.com/adm-cube-infra/Ayakaleaf-texlive-full/blob/main/Deploy.md) |
