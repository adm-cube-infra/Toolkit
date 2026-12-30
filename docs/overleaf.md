# Overleaf 站点

[部署总览](../Deploy.md) · [命令速查](commands.md) · [故障排查](troubleshooting.md)

在门户添加 Overleaf。首次开放前限制为管理员访问。按 [Web 公共流程](web.md) 安装。新站从管理员网络打开 `/launchpad` 创建首位本地应急管理员。保留可用的独立登录，回到门户核对主机身份并启用。已有独立站点请先按下节迁入，跳过新站初始化和 /launchpad。

站点同时部署 Web、Git Bridge、MongoDB、Redis 和账号关联服务。授权后用 `/oidc/login` 登录，创建并保存项目，生成 Git Token 并用 `git ls-remote` 验证。沙箱 TeX Live 镜像和公网入口另行配置。

检查管理后台能区分本地管理员与 Cube ID 管理员。使用普通成员确认项目可见性、分享和协作，再复核 PDF。维护窗口结束后如回到登录页，重新通过 Cube ID 登录并核对原工程。

## 独立站首次迁入

旧容器、旧镜像和原服务器可以都不在。所需输入是同一停机时间点的 `config/`、`data/`，以及门户为新实例签发的 `config.yaml`。管理员负责确认旧站数据完整、配置匹配、镜像来源可信且镜像可获取。迁移工具核对目录、复制内容和归属，并在首次启动时验证服务。它不会修复损坏的旧库或替代数据库升级。

### 适用范围

- Ayakaleaf 6.3.4、MongoDB 单成员副本集 `overleaf`（`mongo:27017`，无数据库密码）、Redis 多文件 AOF 和内置 Git Bridge。数据库数据直接复制。已由 Cube 管理的站点换机使用 [bin/restore](backup-restore.md)。
- 旧站目录中保留 `data/{mongo,redis,overleaf,git-bridge}`，以及 `config/{overleaf.rc,version,variables.env}`。可带原 Logo `config/logo.png` 和 `.gitkeep`。外置存储或额外 Compose 配置请先单独核对，不要在原目录中删除文件来通过检查。
- 工具从 `overleaf.rc` 读取 `MONGO_IMAGE`、`MONGO_VERSION` 和 `REDIS_IMAGE` 的字面值，不执行旧脚本。可以使用补丁标签。若原配置使用 `8.0` 等浮动标签，新机首次拉取到的补丁版本可能不同。已知原摘要或补丁版本时优先在可信冷副本中明确指定。新机不会自动选用 Toolkit 的新装数据库来替代缺失的源镜像。
- 原站启用容器化编译时，在目标配置顶层设置 `sandboxed_compiles: true`。核对宿主机 Docker Socket 授权。手动准备旧工程选用的 TeX Live 和转换镜像，冷备不包含这些镜像。原站域名不变时，保持相同的 HTTPS 入口及原工程路径。

### 停机前

门户登记 Overleaf，下载配置并放入空白的新 Toolkit 根目录。先在目标机准备好证书及私钥，检查镜像仓库访问，**不要提前执行 bin/prepare 或 bin/up**。以下所有命令都由 root 执行。检查可读取仍在运行的旧站或已有副本，不领取门户凭据，不复制业务数据，不启动容器。

```sh
cd /srv/cube-overleaf
bin/migrate --check /srv/old-overleaf-toolkit
```

核对输出的两个数据库镜像引用、预计复制量与剩余空间，另留镜像、临时文件和归档的空间。预检不判断源数据库是否健康，也不保证远程仓库可拉取。若旧机仍在线，停止对外写入并等编辑保存。先停应用再停数据库，防止旧容器自行重启。只持有冷副本时跳过停机命令。

```sh
cd /srv/old-overleaf-toolkit
bin/docker-compose stop sharelatex git-bridge
bin/stop
```

### 迁移与启用

跨机传输时保留原 UID、GID 和权限。目标目录必须与旧站分开，以下路径可以直接指向只有 `config` 和 `data` 的冷副本。

```sh
set -e
cd /srv/cube-overleaf
bin/migrate /srv/old-overleaf-toolkit
bin/plan
# 切换前妥善保存并移出冲突的旧 Nginx 站点配置
bin/up
bin/status
```

执行迁移时旧库须已正常停机。工具拷贝到暂存目录，比较源站前后与副本的内容、属主和权限。复制通过后登记至 `data/ayakaleaf-toolkit/`。目标机可以尚未安装 Docker。首次 `bin/up` 准备依赖、按原引用查找数据库镜像并在缺失时拉取，固定实际仓库摘要，随实例状态备份。只有本地标签且没有可恢复仓库摘要时先准备可拉取的镜像。外层使用临时容器执行旧库归属检查，接管许可不会留在常驻进程中。

若尚未领取凭据且令牌过期，重新下载同一实例的配置，保留原证书路径和编译选项。不要改变实例 UUID。门户确认主机指纹并启用后，用独立账号复查原工程 URL、源码、协作、编译、Git HEAD 和令牌。核对 Logo、邮件及第三方配置。保留本地应急管理员，按人关联其他账号。确认 Cube ID 登录后仍能访问原工程，原密码、旧会话和旧令牌被拒绝。最后恢复写入。

### 中断处理

| 现场 | 处理 |
|---|---|
| 复制或写入所有权失败，尚无正式 `data` | 修复磁盘空间、权限或来源问题，重新执行同一条 `bin/migrate`。失败标记会阻止空站启动。 |
| 副本已落地、登记未完成 | 用同一配置和同一旧站冷副本重新执行 `bin/migrate`。工具核对实例身份、目录、所有权、源站和目标内容后补写登记，无需覆盖原文件。 |
| 提示现场不匹配、来源或副本变化，或旧版本缺少恢复记录 | 保留现场，不手动补写归属文件。核实尚未领取新实例凭据后，使用新的空白目录和可信冷副本重试。 |
| 迁移已完成，启动失败 | 检查镜像、证书、域名和 `bin/logs`。排除问题后重新执行 `bin/up`。不再执行迁移。旧库已有其他实例标记时不要删除标记绕过检查。 |

回退前先隔离并停止新实例，恢复原 Nginx 配置和原站。原站仅包含停机时的数据。若新站已发生编辑、关联或撤权，先核对差异，避免丢稿或恢复已撤销的权限。

## Overleaf 的内层 Toolkit

外层按 `versions.lock` 准备 Ayakaleaf-toolkit，在 `data/ayakaleaf-toolkit/` 安装原生命令、编排模板和说明。空站首次 `bin/up` 调用内层 `bin/init`。共享的 `images.lock` 以外层为准，实际镜像由生成的 Compose 覆盖文件指定。门户接入、实例 UUID、Nginx、数据库编排、日志轮转和账号关联由外层管理。

从旧平铺目录首次切换时，在**更新代码前**用原版执行 `bin/backup` 和 `bin/stop`，核对冷备后再更新外层并运行 `bin/up`。旧数据目录在同一文件系统内移动。原有 Redis 实例保留 RDB，新装实例启用 AOF。不要提前创建内层目录。原版冷备需搭配原版工具恢复。

容器化编译后，CLSI 可能保留已退出的工程容器。Toolkit 仅对无自动重启、名称及唯一编译目录绑定相符的已退出工程容器放行。停机前先阻止新写入并等编译结束。遇到其他挂载冲突时，请核对容器和路径，不要批量删除容器。外层 `bin/stop` 先停应用，再停数据库。

日常启停、更新、卸载、备份和恢复从外层执行，确保边缘服务与门户状态同步。可以进入内层查看原生日志、容器和诊断结果。

```sh
cd data/ayakaleaf-toolkit
bin/docker-compose ps
bin/logs -n 50 web clsi
bin/doctor
```

站点名称、SMTP、模板等写入内层 `config/variables.env`，只允许管理员读取。修改后回到外层运行 `bin/plan`、`bin/up`。先确认生效再备份。认证、数据库等托管参数优先。避免编辑 `overleaf.rc`、`version`、`docker-compose.override.yml`、`bin/` 和 `lib/`，外层会校验这些文件。内层 `MONGO_ENABLED=false` 将副本集初始化交给外层。新装和独立站迁入使用无密码 MongoDB，内层 `bin/mongo` 可以直接查询。已有 RC8 鉴权实例继续保留鉴权。MongoDB 不发布宿主机端口，同一实例网络中的容器可以访问数据库，请勿接入无关容器。

默认未挂载 Docker Socket。需要隔离编译时，先在内层 `config/variables.env` 配好 `TEX_LIVE_DOCKER_IMAGE` 和 `ALL_TEX_LIVE_DOCKER_IMAGES`，确认镜像支持目标架构，再在外层 `config.yaml` 顶层设置 `sandboxed_compiles: true` 并运行 `bin/up`。此选项向 Web 容器提供宿主机 Docker 控制权限，请先核对受信任的镜像和主机隔离要求。

### Overleaf 的 Nginx 与 Logo

默认启用 HTTP/2。普通上传的请求体上限是 100 MiB，Git 为 256 MiB。连接上游最多等待 60 秒，代理读写和向客户端发送数据的相邻两次操作最多间隔 900 秒。内部快照与账号关联接口分别保留 16 MiB 和 64 KiB 限制。应用本身及前置代理还可能有更小的限制。

站点默认使用简体中文（`zh-CN`）。要使用其他语言，在 `data/ayakaleaf-toolkit/config/variables.env` 中显式设置 `OVERLEAF_SITE_LANGUAGE`，再执行 `bin/up`。迁入时保留原站点显式设置的语言。

导航栏默认从同一站点的 `/logo` 加载随包提供的 PNG。自定义图片请放到 `data/ayakaleaf-toolkit/config/logo.png`，大小不超过 4 MiB，不能使用软链接。外层执行 `bin/plan`、`bin/up` 后，Nginx 只提供该实例的图片副本，不开放配置目录。删除自定义文件再执行 `bin/up` 可恢复内置图片。若 `variables.env` 已指定其他图片地址，保留该设置，使用本站图片时可改为 `OVERLEAF_HEADER_IMAGE_URL=/logo`。

需要 HTTP/3 时，在外层 `config.yaml` 顶层加上 `http3: true`，确认 Nginx 支持 HTTP/3 且 UDP 443 可达，然后运行 `bin/up`。默认关闭，关闭时设为 `false` 或移除该字段后重新执行 `bin/up`。TCP 443 和 HTTP/2 保持可用。使用支持对应协议的 curl 从客户端核对直连站点。

```sh
curl --http2 -fsS -o /dev/null -w '%{http_version} %{http_code}\n' https://overleaf.example.org/logo
curl --http3-only -fsS -o /dev/null -w '%{http_version} %{http_code}\n' https://overleaf.example.org/logo
```

## 组件参考

[Ayakaleaf 手册](https://github.com/adm-cube-infra/Ayakaleaf/blob/cube-server-pro/Deploy.md) · [Ayakaleaf-toolkit 手册](https://github.com/adm-cube-infra/Ayakaleaf-toolkit/blob/master/Deploy.md) · [Ayakaleaf-texlive-full 手册](https://github.com/adm-cube-infra/Ayakaleaf-texlive-full/blob/main/Deploy.md)
