# 计算节点

[部署总览](../Deploy.md) · [命令速查](commands.md) · [故障排查](troubleshooting.md)

[手动冷备与重装恢复](backup-restore.md) · 更新不会自动生成冷备份。

## 首次接入

每台计算机只安装一个计算节点。先核实内网 DNS、管理机允许接入的 IPv4 网段、时间同步、本地应急账号与 SSH。保留应急终端。在已有主机上备份 SSH、PAM、sudo、NSS、用户目录和任务，清点本地用户名、UID、GID。接入不会把既有本地账号自动关联给同名用户。已有 SSSD、Cube 或旧台账采集数据时先按 [Compute 部署指南](https://github.com/adm-cube-infra/Compute/blob/main/Deploy.md) 复核和隔离。

管理端使用 DNS 模式时，先在门户的节点登记页查看下一台节点的域名。在管理机上执行 `getent ahostsv4 server1.internal.example.org | awk '{print $1}' | sort -u`，把示例域名换成页面显示的值。结果应只有待登记的内网 IPv4。解析缺失或返回不同地址时不会签发令牌，修正 DNS 或测试环境的 hosts 后再登记。

1. 用 IAM 超级管理员在门户添加计算节点，填写名称、内网 IP，按需指定 UUID。下载配置，安全复制到节点的 /root/config.yaml。节点只访问内网门户，不需要 Web HTTPS 私钥。
2. 在目标节点执行下方命令。安装器先对照配置校验 SHA256，使用管理端发布的接入包。Debian 软件源须可用。不要把令牌作为命令行参数或写入日志。
3. 在门户核对完整 UUID、IP 和主机指纹，确认启用。先使用受限测试账号验证无授权拒绝，再授予此节点的 SSH 权限，测试登录与 sudo 边界。保留应急登录通道。

先按[环境准备](preparation.md)检出对应版本并进入节点专属目录，再执行以下操作。

```bash
chmod 600 /root/config.yaml
mv /root/config.yaml ./config.yaml
bin/up
cat /etc/cube-node-uuid
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
bin/status
```

## 接入台账

等台账准备好来源后，按 [Usage 接入流程](usage.md) 同步相关节点。在计算节点运行下列命令。

如需离线安装 Python 依赖，将与本机架构匹配的 [Usage 离线包](https://github.com/adm-cube-infra/Usage/blob/cube-main/Deploy.md) 放到 runtime/wheels。校验通过才使用。GPU 工具、驱动和采样配置由管理员按硬件准备。

```bash
bin/collect
systemctl list-units 'cube-stream-*' 'cube-collect-*'
journalctl --no-pager -n 40 -u 'cube-collect-*'
```

应同时核对台账的在线状态、最近采样时间和至少一个完整采样周期的报表。服务刚启动不能证明数据已经落库。

## 在役更新

在原部署目录执行 `bin/up`。保留原 config.yaml、runtime、安装缓存和实例数据。已登记的节点沿用主机密钥、节点 UUID 和本机凭据，不需要签发令牌。节点会核对本地三处 UUID、缓存与运行凭据、门户登记的节点编号和主机公钥。版本和配置未变时，启动受管服务并检查 SSH、sudo、SSSD、代理、定时器和已有采集服务。

1. 先在管理机用目标版本的 Toolkit 更新并发布接入包。计算节点使用相同的 Compute、Portal 提交锁。在计算节点的原目录更新 Toolkit，运行 `bin/plan` 查看本地差异。
2. 如果 Compute、Portal 版本或安装器正文发生变化，先保留应急终端，确认可以短暂停止受管服务，在门户对该节点进入维护并下发更新。更新可能重载 SSH 并重启 SSSD。不要同时更换接入包。
3. 运行 `bin/up`。工具从已登记的 HTTPS 门户读取安装器，核对尾行的两项版本与本地锁。安装器正文变化且沿用原摘要时，还会读取锁定的 Compute 源码，核对门户地址与应急账号渲染后的脚本。请预备源码缓存或保证能获取该提交。受管登录配置有人工改动时，先核对差异。预检通过后，由安装器向门户领取更新。门户未下发更新时，安装器无法领取配置。
4. 升级后会核对包内安装器摘要、本机节点凭据并逐项检查服务。成功后自动更新配置中的安装器摘要。运行 `bin/status`，在门户确认策略回执及主机指纹后重新启用，复查真实 SSH 登录、sudo 授权及台账采样。

旧版 Toolkit 首次执行会核对已保存的安装器。若旧安装器没有版本尾行且正文与新安装器一致，工具会记录当前版本并检查服务，跳过安装器。仅凭旧安装器正文无法证明旧包内其他文件版本一致。迁移前请核对原部署版本。如果没有可靠的原包记录，先进入维护并下发更新，再执行一次 `bin/upgrade` 强制应用已核对的接入包。仅 Toolkit 脚本发生变化且版本锁、安装器正文未变时，也会跳过安装器。

### 失败处理和回滚范围

安装器完成后若本机健康检查失败，保留目标版本与原部署目录，检查 `bin/logs` 和失败单元日志。等门户完成核验、允许身份检查后修复故障，再执行 `bin/up`，工具会继续检查，避免重复安装。若安装器本身中断，先核对门户阶段、登录配置及节点身份，按门户提示处理重试。切勿删除 client、UUID 记录或使用新的接入令牌绕过检查。

计算节点无法用 `bin/rollback` 自动还原整机。冷备份含敏感凭据、安装缓存、受管登录配置、实例数据和运行记录，未覆盖全部系统软件、用户目录、主机密钥、登录进程或管理端状态。升级前另做主机备份并保存原 Toolkit 版本。需要回退时，保留本地控制台和现场，先核对当前身份与门户状态，再从升级前备份逐项恢复受影响的文件及配套版本。重载前执行 `sshd -t` 和 `visudo -c`，检查 SSSD、授权策略和应急登录。不要直接解包覆盖运行中的主机。

## 账号范围与零值

Toolkit 的采集服务设置 `ADM_COMPUTE_POLICY=1`。统计范围包含本机独立账号和已启用且有本节点 SSH 权限的 Cube ID。保留 root 的原有采集规则。排除占位账号和同机部署的台账转发账号。身份约每 10 秒刷新一次，已观察到的残余任务仍按实际用量计入。普通用户的有效全零观测共享覆盖记录，报表仍可区分零与未知。

升级时先更新 Usage 服务端及数据库，再切换本节点版本，执行 `bin/up` 和 `bin/collect`。每个来源至少等待一个完整统计周期，核对节点 UUID、最近采样、账号和导出。

## 组件参考

[Compute 手册](https://github.com/adm-cube-infra/Compute/blob/main/Deploy.md)
