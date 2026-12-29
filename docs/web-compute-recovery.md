# Web 与 Compute 手工冷备和整机恢复

[部署总览](../Deploy.md) · [命令速查](commands.md) · [故障排查](troubleshooting.md)

适用范围为同版本、同架构、同实例 UUID、同 IP、同域名的 Debian 13 替换机。允许改变 Toolkit 根目录。恢复前隔离旧机，不允许两个副本同时接收请求。恢复端需要原版本源码和镜像，按原部署方式保证可下载或预置离线材料。

## 备份前

1. 停止新写入，等授权、身份关联、实例调整和密钥轮换事务全部完成。记录各实例完整 UUID、根目录、版本、架构、IP 和时间。不要混用不同维护窗口的备份。
2. 记录原主机 SSH Ed25519 公钥和指纹。备份仅收录主机公钥，新机可更换密钥对。Web 的 HTTPS 证书、私钥及其原路径由管理员另行保管。Compute 另备本地用户、组、锁定的占位账号、家目录、作业和外部数据盘，保留原 UID/GID 及权限。
3. 先在各 Compute、业务 Web，再在管理端逐实例用 root 进入对应 Toolkit 根目录，执行下列命令。运行中的实例直接执行 `bin/backup` 会在结束后自行启动。整组停机请明确先执行 `bin/stop`。Compute 停止的是节点代理、定时任务和采集服务，主机 SSH、SSSD 和用户任务仍在运行，管理员需另行控制登录与写入。

```sh
bin/stop
bin/backup
```

把每个 `backups/<UUID>-<时间戳>-<SHA256>.tar` 原名复制到独立受控存储。归档含数据库、密钥和工作凭据，仅允许可信管理员接触。文件名校验只能发现损坏，请从已确认来源获取归档。常规备份结束后，依次在管理、业务、计算实例运行 `bin/start`。

## 归档范围

| 组件 | 持久数据和主机集成材料 | 恢复时重建 |
| --- | --- | --- |
| 所有 Web | `data/app` 下的接入回执与凭据，`/etc/cube-edge/<站点>/trust.pem`、存在时的 `/var/lib/cube-edge-<站点>/revoked.json` | Nginx 站点、Compose 文件、绑定路径、系统用户、受限 SSH 入口与边缘服务。旧授权快照不导入，等待管理端重新同步 |
| AI | `data/mysql`、`data/ai`、`data/app`。迁移实例另保留切换前的 `data/sqlite` | 本实例 MySQL、AI 与绑定服务容器 |
| Overleaf | 完整的 `data/ayakaleaf-toolkit/`，含原生命令、配置和内层 `data/{overleaf,mongo,mongo-config,redis,git-bridge}` | Web、MongoDB、Redis、Git Bridge 和绑定服务容器 |
| Usage | `data/mysql`、`data/unified`、`data/cluster` 与各来源目录。包含 MySQL 内部证书、实例凭据和台账记录 | 保持原端口和 UUID，按门户清单重建采集用户及转发入口，实时目录等下次采集刷新。内部账号按新机分配系统 UID |
| Compute | `data` 中的安装记录、原登录基线、各 Usage UUID 对应的配置和采集队列。另含 `/root/lab/pre-cache` 中指定的安装脚本与节点密钥、`/var/lib/cube-bindings`、`/etc/cube-node{,-uuid}`、`/etc/cube-push`、`/etc/cube-telemetry`、`/etc/cube-addresses.yaml`、`/etc/sssd/sssd.conf`、`/usr/local/share/ca-certificates/cube.crt`，以及受限的身份关联公钥与 SSSD 映射 | 本机新登录基线归档、PAM/NSS、sudo、SSSD、当前授权副本、转发和采集单元。Python 虚拟环境在 `runtime` 重建。旧机 `before.tgz` 含主机私钥，归档不会包含它 |

## 还原

1. 同版本 Toolkit 放在新的空安装目录，保留版本锁。不要先运行 `bin/init`、生成配置或在门户重新登记。恢复原主机 IP、主机名、DNS、时间同步、SSH 服务。使用新主机本机生成的 SSH Ed25519 密钥对，核对 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` 与控制台显示一致，通过可信渠道交给管理端超级管理员。恢复清单应包含受影响的全部实例和对应新公钥，同一主机上的多个服务使用同一个新主机公钥。Web 还需按原路径放好相同 HTTPS 证书和私钥。需要 sudo、OpenSSH、Python 及 Toolkit 基础依赖。Compute 保留原应急账号，按原始系统基线准备 PAM、NSS 与 sudo；先恢复本地用户、组、占位账号、家目录及其所有权。登录基线有差异时先人工复核。
2. 先恢复并启动管理端，按[恢复总指南](backup-restore.md)使用 `bin/rekey-hosts` 核对并登记所有替换机的新公钥。依次恢复 Web（包含所有 Usage），最后恢复 Compute。每次用 root 进入对应 Toolkit 目录，替换下列归档路径，确认 UUID 后执行恢复。

```sh
archive="/secure-backups/<完整原文件名>"
bin/restore --check "$archive"
bin/restore "$archive"
bin/up
bin/status
```

`--check` 在临时目录解包核对，需预留空间。检查同时显示原指纹与新指纹。恢复写回文件后服务保持停止。首次 `bin/up` 验证门户登记、收据或节点凭据，按原配置重建服务。首次启动时若主机密钥再次变化，或管理端尚未信任新公钥，拒绝启动。Compute 从已验证的门户 HTTPS 回复更新管理端 SSH 主机公钥。已配置采集的节点从门户重新获取各 Usage 转发入口和主机公钥。如仅替换 Usage，未重建的计算节点请各自执行 `bin/collect` 刷新固定公钥。完成前勿使用 `bin/start`。若首次启动中断，排除依赖或网络问题后重试 `bin/up`。若恢复本身中断留下 `runtime/restore.pending`，换回干净基线重新恢复，避免覆盖半完成状态。

3. 在门户确认原 UUID、授权和策略同步。分别复核 AI 模型请求与余额，Overleaf 项目和协作，Usage 历史报表及新采集点，Compute 的 SSH 登录、sudo 边界与应急账号。实际启用的采集器取决于门户当前授权；未启用的来源保留数据，待启用后按部署指南同步。
