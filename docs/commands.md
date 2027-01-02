# 命令与运行状态

[部署总览](../Deploy.md) · [故障排查](troubleshooting.md)

在实例根目录以 root 运行。同一台主机每次只执行一条 Toolkit 管理命令。

## 运维命令

| 命令 | 作用与范围 |
| --- | --- |
| bin/init | 生成管理端配置。允许已有空 data 目录。存在 config.yaml、非空 data 或部署记录时拒绝重复初始化 |
| bin/init --force | 先停服。核对实例和目录后输入 FORCE，保留数据，不自动冷备。覆盖冲突的配置及必要的管理记录。核对后执行 bin/up。恢复或迁入未结束时禁止覆盖 |
| bin/migrate [--check] /旧站绝对路径 | [复制已停机的独立 Overleaf 站点](overleaf.md)，先用 --check 预检，在新实例首次 bin/up 前执行 |
| bin/check、bin/prepare | 检查配置和环境、准备依赖及镜像。首次准备可能安装系统软件，不能代替备份 |
| bin/plan | 预览首装、恢复或更新范围 |
| bin/up | 依据当前配置和版本锁安装、更新、启动或恢复实例 |
| bin/collect | 计算节点读取已确认的台账来源，更新采集服务 |
| bin/status、bin/logs | 查看本机组件状态、日志 |
| bin/stop、bin/start、bin/restart | 操作本实例服务，保留数据。停服务不能替代门户撤权 |
| bin/restore | 在同版本的空白 Toolkit 中校验或恢复归档，详情见[换机流程](backup-restore.md) |
| bin/backup | 在 backups 中生成包含敏感数据的本机 tar 备份。运行中的实例会短暂停止并尝试重新启动。请复制到加密的独立存储 |
| bin/build | Web 实例本地构建并应用源码镜像，详见 [Web 指南](web.md) |
| bin/upgrade、bin/rollback | upgrade 强制走更新流程。rollback 只对 Web 实例切回上一套镜像，数据库须单独核对 |
| bin/remove | 按实例卸载，保留数据和恢复材料。业务实例与计算节点须先在门户停用 |
| bin/purge | Web 实例卸载后核对归属并要求输入 DELETE 与完整 UUID，清除数据、本地配置和运行记录。保留 backups、宿主机软件和预置 HTTPS 文件 |
| bin/version | 查看目标版本和上次成功应用的版本 |
| bin/select-version | 校验签名并切换部署文件，见[升级](upgrade.md) |
| bin/rekey-hosts | 管理端恢复时重新核对主机密钥，见[换机步骤](backup-restore.md#ssh-主机身份已更换) |

## 容器日志轮转

Toolkit 为管理端认证服务、LDAP、可选的 BMC RADIUS 和各 Web 实例的所有容器（含数据库、缓存和辅助服务）逐个设置 Docker `json-file` 日志驱动。每个容器的标准输出和标准错误按 `max-size=50m` 轮转，`max-file=5` 包含当前文件。此设置不修改主机 Docker 默认值，也不管理应用自行写入的文件或 systemd 日志。

旧实例按[升级手册](upgrade.md)更新，Compose 会重建配置变化的容器。仅重启旧容器不会应用新设置。升级前如需保留旧日志，请先导出。升级后可逐个核对，停用的 RADIUS 也可检查。

```bash
read -r -p '容器名或 ID  ' container
docker inspect --format '{{json .HostConfig.LogConfig}}' "$container"
```

## 版本与归属

- [versions.lock](../versions.lock) 锁定组件源码提交。[images.lock](../images.lock) 锁定多架构镜像及构建提交。默认从 Git 和 GHCR 获取，升级前检查差异，禁止把分支头当成已验收版本。
- 本机同一时间只运行一条 Toolkit 管理命令。运行状态在 runtime/state.json，业务数据在当前 Toolkit 的 data/。先用 findmnt -T . 核对系统盘和容量。安装目录和数据目录不要使用符号链接或嵌套挂载。
- 取消接入、强制解除、永久注销都不会远程清理机器。卸载后恢复须保留原凭据和主机密钥，重新下载同一实例的配置。永久注销会封存 UUID，确认不再恢复原身份后再执行。
- 备份与回滚有不同用途。灾难恢复请核验主机、数据、凭据和外部配置，切勿把数据库直接覆盖到正在运行的实例，也不要手改归属记录。

## 强制初始化后启动

1. 已部署实例先执行 `bin/stop`。本版在 data/.cube-stopped.json 写入仅属主可读写的停服记录。它包含实例配置和运行元数据，不包含数据库内容。启动前使该记录失效。
2. 执行 `bin/init --force`，有冲突时输入 `FORCE`。已有安装记录时恢复上次生效的配置。若原目录的 config.yaml 和 runtime/state.json 已丢失，可用有效停服记录重建。旧版只有 .owner 没有任何部署记录时仍须恢复原记录。
3. 首次安装时已有有效配置会沿用。没有配置时生成管理端模板，先填写站点参数。业务实例请使用门户签发的对应配置。已有的非托管数据仅授权当前目录和实例接管。不会自动转换数据库版本、跨机迁移或补发已撤销的身份。原服务专用目录冲突时按对应服务迁入或恢复流程处理。
4. 执行 `bin/check` 和 `bin/up`，再用 `bin/status` 检查服务并读取原数据。保留完整数据目录的跨机恢复请使用 `bin/restore`。
