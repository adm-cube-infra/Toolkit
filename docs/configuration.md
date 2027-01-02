# 实例配置参考

[部署总览](../Deploy.md) · [命令速查](commands.md) · [故障排查](troubleshooting.md)

## 页脚文字

门户和 Usage 实例分别从各自的 `config.yaml` 顶层读取以下可选字段。留空时右侧只显示双时钟。修改后在对应实例目录执行 `bin/up`。

```yaml
footer_text: "实验室计算平台"
```

服务器时钟显示北京时间，本地时钟取浏览器设备的时间和 UTC 偏移。两者都显示日期，页面每秒更新，无需轮询服务器。

## 管理端

首次执行 `bin/init` 会生成带 UUID 的配置，字段参见[模板](../config.example.yaml)。保留 `version: 1` 和 `kind: management`。切换发行版见[版本管理](upgrade.md)。

| 配置 | 操作与影响 |
| --- | --- |
| `instance` | 保持初始化值。SSO 与 Portal 的独立 UUID 首次部署时生成并保存在 `runtime/state.json` 的 `core_ids`。 |
| `site` | 填写管理 IPv4、内外域名、可选后缀和传输模式。IP 模式仍要求浏览器域名可解析。配置外网域名不会自动发布公网入口。 |
| `tls` | 填写证书链与私钥的绝对路径。续签后检查证书匹配并执行 `nginx -t && systemctl reload nginx`。 |
| `portal` | 填写应急账号和允许接入的 IPv4 CIDR。门户接入接口只允许管理 IP 及该网段。接入机器应直接到达内网 Portal。 |
| `smtp` | 生产使用 `starttls`，配置服务器、端口和发件地址。需要认证时填写用户名及权限为 0600 的密码文件绝对路径。 |
| `bootstrap.admin_email` | 首装填写真实的管理员邮箱。 |
| `bootstrap.admin_password` | 可选，省略时随机生成。指定时使用 16 到 128 位英文字母、数字或 `_+.!@%=-`。 |
| `bootstrap.client_cache` | 为空时下载两个架构的 cloudflared。离线可填绝对目录，内含 `cloudflared-linux-amd64` 和 `cloudflared-linux-arm64` 两个普通文件。Compute 安装器会核对 ELF 架构及锁定的 SHA256。此项只控制客户端包下载。 |
| `bmc` | 初装时选择 `enabled: true` 可启用可选模块。设备端目标与实际监听都使用管理 IP 和配置的 `port`，默认 1812。单台设备仍需在门户登记并手工配置固件。 |

### 一次性配置

首次 `bin/up` 成功后，Toolkit 从 config.yaml 移除整个 `bootstrap`，包括业务实例的 `bootstrap.token`。失败时保留原输入供重试。若清理阶段中断，再执行 `bin/up`。若期间手改过文件，先核对变更，按提示手动删除一次性字段。升级和重启沿用数据库中的策略，勿重新粘贴旧配置。

可在管理端已有的 bootstrap 下加入 crypto。未填写的用途沿用默认值。

```yaml
bootstrap:
  admin_email: admin@example.org
  crypto:
    backend: openssl
    ca: {algorithm: P-384, validity_years: 20}
    tls: {algorithm: P-384, validity_years: 10}
    oidc: {algorithm: ES384, validity_years: 10}
    jwt: {algorithm: ES384, validity_years: 10}
    mysql:
      ca: {algorithm: P-384, validity_years: 10}
      server: {algorithm: P-384, validity_years: 10}
      client: {algorithm: P-384, validity_years: 10}
```

后续由超级管理员在 **授权管理 → 证书管理 → 密码学策略** 修改。保存后新签发使用新策略，现有证书继续使用到轮换。有效期指证书期限，登录令牌的寿命单独控制。

管理端安装时同时配置 Cube ID 邮件找回流程，修改 SMTP 后通过管理端更新同步。找回前仍需通过已绑定的二次验证。重置成功后仅注销该账号的 Cube ID 网页会话，不会中断已有 SSH 连接和任务。

仅隔离测试可将 `smtp` 替换为以下配置。门户通过本机回环投递，authentik 通过认证容器网桥网关投递。收件箱不向外转发，验证码和找回密码链接只在内存保留 10 分钟，读取一次即删除，服务重启后清空。

```yaml
smtp:
  mode: sink
  host: 127.0.0.1
  port: 10259
  sender: portal@example.org
  user: ""
  password_file: ""
```

## 门户签发的实例配置

门户为每个 Web 实例或计算节点单独签发文件。JSON 形式的内容也是有效 YAML。文件名保持 `config.yaml`，放在对应 Toolkit 根目录，所有者为 root，权限 0600。不要把同一文件分发到多台机器。不要自行修改身份、管理地址、信任材料和一次性令牌。

| 对象 | 可核对或按需调整的内容 |
|---|---|
| Web | 证书路径 `tls.certificate`、私钥路径 `tls.private_key`。SSH 端口非 22 时调整顶层整数 `ssh_port`。 |
| Overleaf | [站点自定义、Logo、HTTP/3 和沙箱](overleaf.md)。区分外层配置与内层环境变量。 |
| Compute | 核对节点地址、UUID 和登记信息。计算节点接入不使用 Web 私钥。 |
| BMC | 管理端的 `bmc` 控制 RADIUS 服务。单台设备在[固件中配置](bmc.md)，无需单独的 Toolkit 目录。 |

配置生效后保留原目录、`runtime/state.json`、`data/` 和凭据。不要将门户下载文件用作组件仓库的手工配置。接入完成后清除下载副本，更新时在原目录操作。管理地址等变更有额外限制，见[管理机配置变更](management.md#修改配置)。
