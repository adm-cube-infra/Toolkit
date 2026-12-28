# Cube Toolkit

[从零部署](Deploy.md) · [命令速查](docs/commands.md) · [配置参考](docs/configuration.md) · [故障排查](docs/troubleshooting.md)

管理员在目标机执行部署，门户管理实例登记、权限和回执。管理端在同一套工具中运行 SSO、Portal 和管理节点 SSH，按需启用 BMC。每台计算节点和每个 Web 实例各用一个独立目录。

| 任务 | 手册 |
|---|---|
| 规划主机、网络、证书和发行版 | [环境准备](docs/preparation.md) · [源码锁](versions.lock) · [镜像锁](images.lock) |
| 建立身份服务 | [管理端](docs/management.md) · [BMC](docs/bmc.md) |
| 接入现有或新服务器 | [Compute](docs/compute.md) · [Usage](docs/usage.md) |
| 安装独立域名的站点 | [Web 公共步骤](docs/web.md) · [AI](docs/ai.md) · [Overleaf](docs/overleaf.md) |
| 日常维护和换机 | [升级与回滚](docs/upgrade.md) · [冷备与恢复](docs/backup-restore.md) · [卸载与注销](docs/removal.md) |

软件更新不会自动生成冷备。升级或换机前，请保留同一维护窗口内的归档、原工具提交、镜像和外部凭据。门户操作、身份关联与权限管理见[平台文档](https://github.com/adm-cube-infra/Docs)。
