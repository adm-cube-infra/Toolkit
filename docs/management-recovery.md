# 管理节点冷备份与恢复

[部署总览](../Deploy.md) · [命令速查](commands.md) · [故障排查](troubleshooting.md)

本指南适用于使用当前 Toolkit 部署的 Debian 13 管理机。SSO、Portal、管理机 SSH 和启用的 BMC RADIUS 一起恢复。同机部署的 Web 服务仍然各有独立的 Toolkit 和备份。

## 停机与备份

1. 安排统一维护窗口，暂停修改授权、接入、解绑和证书轮换，等待待处理操作结束。保留物理控制台或本地应急账号。
2. 先停采集和业务，再停管理端。在每个实例自己的 Toolkit 目录中以 root 执行以下命令。等最后一份归档完成再启动任何服务。运行时直接执行 `bin/backup` 会临时停机并尝试重启该实例，跨实例冷备请显式停机。

```bash
bin/stop
bin/backup
ls -lh backups/
```

3. 保存所有归档的原文件名，并记录本次维护窗口、实例 UUID、主机、Toolkit 版本及提交。把同批归档复制到独立的加密存储，另存 SHA-256 清单。文件名上的校验值只检测内容损坏。恢复时只使用来源可信的归档。
4. 备份后继续运行原环境时，先在管理端执行 `bin/start`，验证身份登录，再依次启动业务和采集。恢复演练须先隔离原环境，避免同一身份的两个实例同时在线。

### 哪些材料需要另存

| 材料 | 保管方式 |
| --- | --- |
| 两套 PostgreSQL、SSO 运行数据、内部签发密钥、管理策略、接入记录、服务凭据与内部 SSH 连接私钥 | 管理端归档已包含，按最高敏感级别保管 |
| Web HTTPS 证书链和私钥、配置中引用的 SMTP 与 Cloudflare 凭据文件 | 另存原文件及其绝对路径。归档里的服务配置仍可能含有敏感值 |
| 宿主 SSH 主机身份、应急账号、管理员登录密钥、系统信任根 | 归档只记录 Ed25519 主机公钥。允许更换主机密钥。另行保管应急账号、登录密钥与系统信任配置 |
| DNS 或 hosts、网络与防火墙、独立的反向代理、Tunnel 和 Access | 另存配置。实体 BMC 的设置也由设备自行保管 |
| 同机业务实例、用户家目录、外部数据库及存储 | 各自单独备份。管理端恢复不会替换系统的 passwd 或还原整机 |

管理端的 SSO 数据在 `data/lab/auth/`，Portal 数据库在 `data/portal-pg/db/`。`/root/lab` 链接到本实例的 `data/lab`。两个数据库各自挂载到容器的 `/var/lib/postgresql`。管理端程序通过专用本机套接字访问 Portal 库。单独复制 `data/` 会遗漏安装记录、受管主机配置和服务材料。

## 在新管理机恢复

1. 准备相同架构、同一主机名和管理 IP 的干净 Debian 13。先还原 DNS、时间、外部证书和凭据，保证本地应急账号存在。替换机可以使用新生成的 SSH 主机密钥对。在可信控制台执行 `sshd -t`，并用 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` 记录新指纹。确认 SSH 服务已加载对应密钥。确认新主机可安装系统依赖并拉取锁定的 PostgreSQL 等镜像。旧版归档须先用对应旧版恢复，验证后再升级。
2. 获取与备份完全相同的 Toolkit 代码和锁文件。新路径可以与原机不同，保持全新目录，不运行 `bin/init`，不预放 `data`、`config.yaml` 和旧运行记录。确保有归档解包及安装依赖所需的空间。若管理端与 Web 同机，先恢复管理端。
3. 以 root 在新目录执行下列命令。将示例路径替换为保留完整原文件名的归档。`--check` 临时解包并核对实例、主机和端口等条件，缺基础依赖时启动脚本可能先安装依赖。如果主机公钥已变化，将恢复提示中的新指纹与控制台记录比对。确认无误并确保原管理机离线后，按提示输入完整管理 UUID。

```bash
archive=/mnt/backup/请替换成完整归档名.tar
bin/restore --check "$archive"
bin/restore "$archive"
bin/check
bin/up
bin/status
```

4. 恢复会重新建立服务账号、调整受管服务数据的属主、重新生成绑定挂载和 LDAP 内网规则。恢复成功后管理端保持停机。首次执行 `bin/up` 复核数据库身份并按新机器的配置接入 PAM、SSH 和 sudo。此次必须使用原配置。此时会再次核对 SSH 主机密钥与恢复时一致。保留独立的本地控制台会话，验收后再退出。
5. 核对挂载和数据库，再核对门户登录、原账号权限、证书与各实例 UUID。

```bash
docker inspect "$(docker compose -p cube-portal-pg ps -aq portal-pg)" --format '{{range .Mounts}}{{println .Source .Destination}}{{end}}'
runuser -u postgres -- psql -h /var/lib/cube-portal-socket -p 15432 -d cube_portal -Atc 'show data_directory'
sshd -t
visudo -c
```

数据库应报告容器内路径 `/var/lib/postgresql/18/docker`。宿主机对应挂载源应为当前 Toolkit 的 `data/portal-pg/db`。

重启后先等两个数据库、SSO 和 LDAP 就绪。启动初期角色同步可能收到临时 502，服务会自动重试。在门户核对最新策略版本和目标节点回执。若系统服务持续失败，检查 `systemctl --failed`、`journalctl -b -u cube-roles.service` 和 `bin/status`。替换管理机后，原计算节点的 SSH 信任仍指向旧主机密钥，按下一步核对和更新。

6. 管理端启动后，按[恢复总指南](backup-restore.md)通过 `bin/rekey-hosts` 核对并更新已更换主机密钥的业务及计算实例。管理机同机部署的 Web 实例也在此范围内。若管理机只部署管理端，该机本身无需写入清单。一同恢复的计算节点在首次启动时重新取得管理机公钥。对于没有重建的计算节点，请从可信控制台核对管理机新公钥，在每个节点的 `/etc/cube-push/hosts` 中保留原地址，仅替换该地址对应的公钥，执行 `systemctl restart cube-agent`，再在门户核对节点已上线。人工 SSH 客户端应先通过可信渠道核对新指纹，再更新对应的 known_hosts 条目。
7. 按同一维护窗口[先恢复 Web，再恢复计算节点](web-compute-recovery.md)，检查推送回执、SSH 和台账采集。启用 BMC 的站点还应检查设备授权和 RADIUS 登录。没有已登记设备时监听器可以停用。最后恢复对外流量。

SSH 主机密钥与内部签发密钥、服务间连接密钥的用途不同。内部身份校验失败时请核对同批归档，不能用新生成的内部密钥替代。正式恢复中断后若存在 `runtime/restore.pending`，保留现场排查，修正原因并在干净的目标环境重试。不要删除标记后强行启动，也不要混用不同时间点的策略与业务数据。
