# 环境准备与版本固定

[部署总览](../Deploy.md) · [命令速查](commands.md) · [故障排查](troubleshooting.md)

使用 Debian 13 AMD64 或 ARM64，在目标机以 root 执行。确认已准备编辑器，文中 `editor` 可替换为本机已有的编辑器。以下示例使用管理机 M、独立业务机 W 和两台计算节点 C1、C2。也可以让业务与管理端同机，每个实例使用自己的目录。管理端与节点不要混装在同一操作系统。

## 时区

管理机、业务机和计算节点统一使用中国标准时间（UTC+8）。安装前在每台主机确认已安装 `tzdata`，并执行以下命令。

```bash
timedatectl set-timezone Asia/Shanghai
date '+%F %T %Z %z'
```

应显示 `CST +0800`。Toolkit 生成的容器配置使用 `Asia/Shanghai`。PostgreSQL 的默认会话和日志时区也使用该区域，MySQL 默认使用 `+08:00`。应用内部以 UTC 读写的时间和 Unix 时间戳保持原有语义，无需迁移历史数据。

## 先确定入口

| 机器 | 首装前准备 | 完成标志 |
|---|---|---|
| M | 内网固定地址、内外域名、可信证书、应急账号、接入网段、SMTP。决定是否启用 BMC | 可用独立控制台或第二条 SSH 会话恢复 |
| W | 业务域名、证书及 SSH，允许管理端通过内网访问 | 管理机和业务机对同一站点解析一致 |
| C1、C2 | 逐台清点本地账号、UID/GID、SSSD、PAM、SSH、作业和主目录 | 原账号与数据已备份，保有本地应急通道 |

- **首装决定**。使用 RADIUS 时先看 [BMC](bmc.md)。现有管理端的 BMC 开关和端口、SMTP 模式、管理地址、域名等不能靠普通升级切换。
- 新克隆机在登记前生成独立 machine-id 和 SSH 主机密钥。已有机器保持原身份。确认时间同步，在目标机可信控制台执行 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` 记录指纹。
- 以 `site.internal_domain: internal.example.org`、空后缀、DNS 模式为例，`id`、`portal`、`management` 三个主机名均指向 M。独立业务域名分别指向承载该实例的主机。计算节点名称以门户登记页为准。对每个完整域名执行 `getent ahostsv4 域名 | awk '{print $1}' | sort -u`，应得到唯一预期地址。浏览器也需正确解析。
- HTTPS 完整证书链与无口令私钥预置在 M 和各 Web 主机，默认路径为 `/etc/cube/tls/fullchain.pem` 和 `/etc/cube/tls/privkey.pem`。私钥权限 0600。门户只保存路径。私有 CA 需要在使用方建立信任。
- 确认 Debian 软件源、GitHub、GHCR、Docker Hub 可用。代理分别配置给执行命令的终端和 Docker 守护进程。内网地址及域名直连。安装采集器时同样需要获取源码。
- 用 `df -h` 和 `findmnt -T /root` 检查目标盘、镜像和备份空间。每个实例使用独立的真实目录，不使用符号链接或嵌套挂载。

## 每个实例准备一份工具

下例为管理机。其他实例将第一行换为相应目录，例如 `/root/cube-compute`、`/root/cube-ai`、`/root/cube-usage` 或 `/root/cube-overleaf`。同机同类应用用不同名称。只在新目录执行。

```bash
dir=/root/cube-management
set -e
umask 077
apt-get update
apt-get install -y git gpgv ca-certificates python3 python3-yaml openssl openssh-server
git clone https://github.com/adm-cube-infra/Toolkit.git "$dir"
cd "$dir"
bin/select-version v0.1.0-rc.17
bin/version
```

确认签名与目标版本，所有实例选择相同版本。选版会切换到对应标签的文件。请阅读所选版本随附的手册。管理端继续[首装](management.md)，其他实例从门户领取配置。仅管理端执行外层 `bin/init`。
