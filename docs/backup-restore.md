# 手动冷备与系统重装

[部署总览](../Deploy.md) · [命令速查](commands.md) · [故障排查](troubleshooting.md)

每份 Toolkit 只操作本实例。在同一台机器上安装管理端和 AI，就要分别运行两次。管理端归档包括 SSO、门户、管理节点和受管 RADIUS 配置。外部设备本身的配置需要另存。

先阅读对应的[管理端清单](management-recovery.md)或[业务与计算节点清单](web-compute-recovery.md)。恢复范围为相同架构、同版本、同主机名、IP 和域名的干净 Debian 13，可以改变 Toolkit 安装目录。旧机需要完全隔离。永久注销的 UUID 不能用备份重新接入。

## 维护窗口

1. 记录各主机、实例 UUID、部署目录、版本和源码提交。冻结登录、授权、接入和业务写入，等待正在执行的任务结束。保留本地应急入口，若需保留旧 SSH 身份则另存其密钥对。另存外部 HTTPS 证书与私钥、外部凭据、系统账号与用户文件。核对版本锁、镜像、源码和发行版是否能重新获取。
2. 在每台计算节点执行 `bin/stop`，再停各 Web 实例，最后停管理端。另行控制 SSH 登录、用户作业、外部代理及绕开服务的写入。确认全部停妥后，在每个目录分别执行下列命令。

```bash
bin/version
git rev-parse HEAD
df -h .
bin/backup
```

3. 记录输出的完整路径和成功退出码。归档包含 `data/`、已部署配置、运行记录及组件清单指定的系统材料。归档是含密钥的明文 tar，原名含内容 SHA-256。通过受保护通道复制到独立加密存储，另存可信摘要并核验。保管同一维护窗口的整组归档，勿混用不同批次的策略、UID 分配和业务状态。直至全部复制成功前保持停写。
4. 如果原机继续使用，按管理端、业务、计算节点的顺序分别执行 `bin/start` 并验证。单独对运行中实例执行 `bin/backup` 时会临时停服并尝试重启，整套备份应先统一停止。更新不会自动生成冷备份。

## 新机器

先准备网络、外部证书、密钥、应急账号和组件清单所需的宿主材料。确认旧机已离线。先恢复管理端并验证认证和门户，再逐个恢复业务，最后处理计算节点。每个实例选一个新的空目录，按原提交检出。预留容纳暂存解包、系统材料和镜像的空间。

```bash
umask 077
apt-get update
apt-get install -y git ca-certificates python3 python3-yaml openssl
read -rp '原 Toolkit 提交 SHA > ' rev
read -rp '新 Toolkit 绝对路径 > ' target
read -rp '可信归档绝对路径 > ' file
git clone https://github.com/adm-cube-infra/Toolkit.git "$target" &&
cd "$target" && git checkout --detach "$rev" &&
bin/restore --check "$file"
```

预检会暂时解包。核对归档来源、UUID 和目标后，执行恢复并按提示输入完整 UUID。无需重新登记或运行 `bin/init`。

```bash
bin/restore "$file" && bin/up && bin/status && bin/plan
```

恢复后检查原实例身份、门户账号及授权、SSH、用量历史和新采集、AI 原密钥与用量、Overleaf 工程内容和协作。验证完成后才恢复对外服务。若中途失败，保留现场及归档，勿删除恢复标记或手工改写归属记录。修复原因后使用干净系统重试。归档校验值仅用于检测损坏，不能证明来源。

## SSH 主机身份已更换

可让重装后的系统生成自己的 SSH 密钥。不要复制另一台仍在线机器的密钥。先在每台新机的可信控制台运行以下命令，将示例 IP 改为原接入 IP。把每台机器的第一条输出通过可信渠道合并到管理端的 `/root/replacement.pub`，同一 IP 只写一次。第二条用于独立核对。

```bash
awk '{print "192.0.2.11", $1, $2}' /etc/ssh/ssh_host_ed25519_key.pub
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

管理端恢复且已执行 `bin/up` 后，其他实例启动前，在**管理端 Toolkit** 以 root 执行下列操作。只列有已接入 Web 或计算节点的地址。管理端自己的主机身份在管理端恢复过程中核对，若同机还运行 AI 等业务，也须为该 IP 提供一行。不要从未认证的网络扫描结果直接导入。

```bash
bin/rekey-hosts --check /root/replacement.pub
bin/rekey-hosts /root/replacement.pub
```

核对每行 IP、实例 UUID、旧指纹和新指纹。同 IP 的所有在线登记业务一起变更，列表不符请取消。按提示输入管理端 UUID 后，工具在事务中复核和更新登记，再刷新计算节点的 SSH 信任表。若刷新失败，处理未完成接入并重新执行，确认成功前不要放行。原有实例凭据和来源限制仍需匹配。

再恢复 Web 和 Compute。计算节点在恢复启动时通过原凭据向 HTTPS 门户确认管理端新公钥。SSH 使用者也须从可信渠道核实新指纹后更新各自的 known_hosts。未随同恢复的节点需另行刷新它们对更换主机的信任，并验证回连和采集。
