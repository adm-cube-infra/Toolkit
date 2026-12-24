# Cube Toolkit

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
| bin/up | 检查、准备、安装或恢复实例。重复执行时核对身份。台账来源变化后先在业务机同步 |
| bin/collect | 计算节点读取已确认的台账来源，更新采集服务 |
| bin/status、bin/logs | 查看本机组件状态、日志 |
| bin/stop、bin/start、bin/restart | 操作本实例服务，保留数据。停服务不能替代门户撤权 |
| bin/backup | 在 backups 中生成包含敏感数据的本机 tar 备份。运行中的实例会短暂停止并尝试重新启动。请复制到加密的独立存储 |
| bin/build | Web 实例本地构建并应用源码镜像，详见 Web 指南 |
| bin/upgrade、bin/rollback | Web 升级前冷备，回退使用上次记录的镜像。数据库变更须另外评估。Compute 按门户更新流程操作，管理端单独维护 |
| bin/remove | 按实例卸载，保留数据和恢复材料。业务实例与计算节点须先在门户停用 |
| bin/purge | Web 实例卸载后核对归属并要求输入 DELETE 与完整 UUID，清除数据、本地配置和运行记录。保留 backups、宿主机软件和预置 HTTPS 文件 |

## 版本与归属

- [versions.lock](versions.lock) 锁定组件源码提交。[images.lock](images.lock) 锁定多架构镜像及构建提交。默认从 Git 和 GHCR 获取，升级前检查差异，禁止把分支头当成已验收版本。
- 本机同一时间只运行一条 Toolkit 管理命令。运行状态在 runtime/state.json，业务数据在 /var/lib/cube/ 下的完整 UUID 目录。先用 findmnt -T /var/lib 核对系统盘和容量。安装目录和数据目录不要使用符号链接或嵌套挂载。
- 取消接入、强制解除、永久注销都不会远程清理机器。卸载后恢复须保留原凭据和主机密钥，重新下载同一实例的配置。永久注销会封存 UUID，确认不再恢复原身份后再执行。
- 备份与回滚有不同用途。灾难恢复请核验主机、数据、凭据和外部配置，切勿把数据库直接覆盖到正在运行的实例，也不要手改归属记录。
