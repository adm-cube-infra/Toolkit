# 从空白主机部署 Cube ID

[部署前检查](docs/preparation.md) · [配置参考](docs/configuration.md) · [命令速查](docs/commands.md) · [排障](docs/troubleshooting.md)

此流程使用 Cube Toolkit。管理员在目标主机执行命令，门户负责签发配置、接收回执和管理权限。以下示例使用管理机 M、业务机 W 和计算节点 C1、C2。只需登录和目录服务时可直接[手动安装 SSO](https://github.com/adm-cube-infra/SSO/blob/main/Deploy.md)。

## 1. 建立管理端

先按[环境准备](docs/preparation.md)选择发行版，在 M 准备独立目录。需要 RADIUS 时提前决定开关和端口。按[管理机安装](docs/management.md)生成配置、填写域名、网段、邮件及凭据路径，再启动。

**继续条件**。管理员能登录门户、完成邮箱验证并创建测试成员，认证与目录服务正常，受管策略已生效，本地应急账号仍可单独登录。

## 2. 每次接入一个实例

可任选顺序。每台计算节点和每个业务站点都应先在目标机按[环境准备](docs/preparation.md)检出同一版本，进入该实例目录。超级管理员在门户登记，按需指定 UUID。通过已核验的通道传输配置，完成当前实例的身份核对、确认启用和策略回执后再接入下一个。不要把入口相同的两个站点当作同一实例。

| 目标 | 路线 | 通过条件 |
|---|---|---|
| C1、C2 | [计算节点](docs/compute.md)，逐台登记 | 普通成员仅能进入授权节点，原本地账号和文件保持原归属 |
| W 上的台账 | [Usage](docs/usage.md)，可先空载 | 加入来源后，节点出现新快照和历史采样 |
| W 上的模型服务 | [AI](docs/ai.md) | 独立应急登录、统一登录、未授权拒绝和已配置渠道验证 |
| W 上的论文站点 | [Overleaf 新站](docs/overleaf.md) · [独立站迁入](docs/overleaf.md#独立站首次迁入) | 工程可保存和重新打开，Git 权限、协作及编译符合配置 |
| 任意设备的带外管理 | [BMC](docs/bmc.md)，在设备固件中保存配置 | 新会话按设备授权，未获授权时拒绝 |

Web 服务共享[业务机准备和接入流程](docs/web.md)。同机多个应用共用宿主机软件，每个实例分别管理数据、凭据和容器。已有独立账号不会因用户名或邮箱相同而自动合并，迁移前请做[身份关联预览](https://github.com/adm-cube-infra/Docs/blob/main/superadmin-guide/identity-mapping.md)。

## 3. 交接与日常维护

- 对照门户记录各实例的目录、主机、UUID、版本和负责人。单独保管应急凭据、站点 HTTPS 私钥与备份。
- 从普通用户和管理员两侧核对允许与拒绝结果。按[验收清单](https://github.com/adm-cube-infra/Docs/blob/main/validation/checklist.md)记录未测项目。公网入口需另行配置。
- 平时用 [命令速查](docs/commands.md) 管理启停。更新前安排[冷备](docs/backup-restore.md)，按[升级指南](docs/upgrade.md)逐个操作。退役前先分清[停用、卸载与永久注销](docs/removal.md)。

### 内部密钥升级

新装管理端默认生成独立 P-384 密钥，首装可在 [bootstrap.crypto](docs/configuration.md) 调整。新装 Usage 在创建并核对数据库实例后，使用报表账号验证 MySQL TLS，再启动 Web。已初始化实例沿用原证书。迁移旧版时先部署支持 ES384 的门户和 Usage，同时核对全部 OIDC 客户端。随后在门户证书管理逐项轮换。根 CA 轮换会重启相关服务，应安排维护窗口。完成后用新浏览器会话登录各站，再验证计算节点和 RADIUS。
