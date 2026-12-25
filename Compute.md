# 计算节点

## 首次接入

每台计算机只安装一个计算节点。先核实内网 DNS、管理机允许接入的 IPv4 网段、时间同步、本地应急账号与 SSH。保留应急终端。在已有主机上备份 SSH、PAM、sudo、NSS、用户目录和任务，清点本地用户名、UID、GID。接入不会把既有本地账号自动关联给同名用户。已有 SSSD、Cube 或旧台账采集数据时先按 [Compute 部署指南](https://github.com/adm-cube-infra/Compute/blob/main/Deploy.md) 复核和隔离。

管理端使用 DNS 模式时，先在门户的节点登记页查看下一台节点的域名。在管理机上执行 `getent ahostsv4 server1.internal.example.org | awk '{print $1}' | sort -u`，把示例域名换成页面显示的值。结果应只有待登记的内网 IPv4。解析缺失或返回不同地址时不会签发令牌，修正 DNS 或测试环境的 hosts 后再登记。

1. 用 IAM 超级管理员在门户添加计算节点，填写名称、内网 IP，按需指定 UUID。下载配置，安全复制到节点的 /root/config.yaml。节点只访问内网门户，不需要 Web HTTPS 私钥。
2. 在目标节点执行下方命令。安装器先对照配置校验 SHA256，使用管理端发布的接入包。Debian 软件源须可用。不要把令牌作为命令行参数或写入日志。
3. 在门户核对完整 UUID、IP 和主机指纹，确认启用。先使用受限测试账号验证无授权拒绝，再授予此节点的 SSH 权限，测试登录与 sudo 边界。保留应急登录通道。

```bash
umask 077
apt-get update
apt-get install -y git ca-certificates
git clone https://github.com/adm-cube-infra/Toolkit.git /root/cube-compute
cd /root/cube-compute
mv /root/config.yaml ./config.yaml
bin/up
cat /etc/cube-node-uuid
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
bin/status
```

## 接入台账

计算节点可先于 Usage 上线。新增或调整采集范围后，在对应 Usage 业务机运行 bin/up，确认其已启用并同步来源，再在相关计算节点的 Toolkit 目录执行 bin/collect。该命令使用节点现有身份读取已授权的采集目标，按 Usage 实例 UUID 分开存放凭据、端口、缓存和 systemd 单元。身份来源改变时须重新同步，不会由门户远程执行安装命令。

如需离线安装 Python 依赖，将与本机架构匹配的 [Usage 离线包](https://github.com/adm-cube-infra/Usage/blob/cube-main/Deploy.md) 放到 runtime/wheels。校验通过才使用。GPU 工具、驱动和采样配置由管理员按硬件准备。

```bash
bin/collect
systemctl list-units 'cube-stream-*' 'cube-collect-*'
journalctl --no-pager -n 40 -u 'cube-collect-*'
```

应同时核对台账的在线状态、最近采样时间和至少一个完整采样周期的报表。服务刚启动不能证明数据已经落库。

## 维护与退出

- 重复 bin/up 会核对原节点身份。升级前先在门户进入维护、下发更新并复核接入包摘要，在目标机运行 bin/upgrade。升级过程可能重载 SSH，保留本机终端。
- bin/stop 仅停止受管代理、定时器和采集等服务。SSH 授权仍取决于节点已有策略。需要撤权时在门户停用并核对回执。
- 停用后执行 bin/remove，脚本核对身份与受管文件，再禁用相关服务并恢复安装前的登录配置。若登录配置被另行修改，先人工核对差异。保留节点凭据、主机密钥、安装缓存、业务数据和本地账号。
- 恢复时重新签发同一实例的接入配置，覆盖此目录的 config.yaml 后执行 bin/up，核实指纹再次启用。需要采集时重新同步台账。若决定永久注销，在门户归档原节点。节点包含宿主机身份和用户数据，Toolkit 拒绝自动 purge。更换主机或重装后作为新实例登记。

卸载前会保存正在使用的 PAM 账号规则。恢复时会同时核对安装前的内容及保存的规则摘要。若管理员改过 common-account，先检查差异和本地应急登录，工具会拒绝覆盖。接入中断后先看门户状态，已领取令牌并进入失败状态时，在门户选择重试，再到原目录运行 bin/up。若需重新签发令牌，替换配置时仍使用同一节点 UUID。恢复后在关联的 Usage 机运行 bin/up，再在该节点运行 bin/collect。

恢复节点后需逐个检查关联台账。节点离开台账授权范围会停止原 Cube ID 的记录共享。即使恢复原 UUID 和采集，也不能据此推断成员已重新获得查询权。请超级管理员在身份关联中选择对应台账的节点记录，按 UID 核实账号、时间范围及历史归属，预览并重新授权，再由成员复查个人报表和集群总计。
