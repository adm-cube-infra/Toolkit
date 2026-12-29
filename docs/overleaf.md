# Overleaf 站点

[部署总览](../Deploy.md) · [命令速查](commands.md) · [故障排查](troubleshooting.md)

在门户添加 Overleaf。首次开放前限制为管理员访问。按 [Web 公共流程](web.md) 安装。新站从管理员网络打开 `/launchpad` 创建首位本地应急管理员。保留可用的独立登录，回到门户核对主机身份并启用。已有独立站点请先按下节迁入，跳过新站初始化和 /launchpad。

站点同时部署 Web、Git Bridge、MongoDB、Redis 和账号关联服务。授权后用 `/oidc/login` 登录，创建并保存项目，生成 Git Token 并用 `git ls-remote` 验证。沙箱 TeX Live 镜像和公网入口另行配置。

检查管理后台能区分本地管理员与 Cube ID 管理员。使用普通成员确认项目可见性、分享和协作，再复核 PDF。维护窗口结束后如回到登录页，重新通过 Cube ID 登录并核对原工程。

## 独立站首次迁入

适用于 Ayakaleaf 6.3.4、MongoDB 8.0 单成员副本集 `overleaf`（`mongo:27017`，无数据库密码）、Redis 7.4 AOF 和内置 Git Bridge。旧站应使用标准的 `data/{mongo,redis,overleaf,git-bridge}`。外置数据库、非标准路径、已有 Cube 实例、容器卷挂载在旧 data 下等场景请先单独核实。已接入 Cube 的站点换机使用 [bin/restore](backup-restore.md)。

1. 在门户登记 Overleaf，沿用原站域名。将下载的 `config.yaml` 放入**空白的新 Toolkit 根目录**，准备好证书。首次接管前不要运行 `bin/up` 或 `bin/prepare`。旧站如开启容器化编译，确认允许 Web 使用宿主机 Docker Socket，在新配置顶层加入 `sandboxed_compiles: true` 并准备原有 TeX Live 等镜像。门户下载的 JSON 格式也是 YAML，编辑时注意逗号。
2. 核对来源和旧站备份，留出完整副本和新镜像所需空间。保存原站 Nginx 配置。暂停对外写入，等协作内容保存完毕。停掉应用后再停数据库。防止旧容器由 Docker 自动拉起。跨机迁移先将旧站配置和数据按原 UID、GID、权限复制到装有 Docker 的目标机。不要把生产密钥提交到 Git。
3. 以下示例由 root 在同一主机执行。迁移读取旧站配置，不执行旧脚本。仅复制 `config` 和 `data`，不复用旧版 bin、lib 或 Compose 覆盖。配置应包含 `overleaf.rc`、`version`、`variables.env`，可带 `logo.png` 和 `.gitkeep`。如有其他文件，先在独立的冷副本核对并整理，保留原件。

```sh
set -e
cd /srv/old-overleaf-toolkit
bin/docker-compose stop sharelatex git-bridge
bin/stop

cd /srv/cube-overleaf
bin/migrate /srv/old-overleaf-toolkit
bin/plan
# 先移出旧站同域名的 Nginx 配置，保留回退副本并确认 nginx -t 通过
bin/up
bin/status
```

迁移会核对运行容器、MongoDB 停机标记、Redis AOF 清单、文件内容、所有者和权限。副本位于 `data/ayakaleaf-toolkit/`。旧站保持停机。若迁移预检失败，修正后重新运行 `bin/migrate`。已完成复制后不会重复覆盖。首次 `bin/up` 才向门户领取实例凭据，并在临时容器中执行镜像自带的旧库归属检查。接管变量不会写入常驻容器。发现不匹配的实例标记时停止，禁止删除标记绕过检查。

如果复制耗时超过门户令牌有效期，且尚未领取接入凭据，请在门户重新下载同一实例的配置，保留 `sandboxed_compiles` 和证书路径。不要在已复制的目录中改用另一个实例的配置。

4. 到门户核对主机指纹并确认启用。检查原账号登录、工程 URL、源码、分享、协作写入、重新编译和 Git HEAD。核对有效令牌和已撤销令牌各一枚。复查 SMTP、GitHub、Zotero、AI 和站点 Logo。原邀请密钥和第三方密钥保留在 `variables.env`。原注册、认证、数据库地址等由 Cube 接管。原会话可能需要重新登录。
5. 先保留本地应急管理员。由 IAM 超级管理员逐个关联用户，在门户授予实例访问权。关联会撤销原密码、会话及 Git 等令牌。原管理员应显示“管理 · Cube ID”。最后再开放用户写入。

回退时先隔离并停止新实例，再恢复原 Nginx 配置和原站。旧目录只包含停机时的数据，切换后产生的编辑、账号关联、令牌撤销和权限变化不会自动回写。已有新写入时先核对差异再决定是否回退。

## Overleaf 的内层 Toolkit

外层按 `versions.lock` 准备 Ayakaleaf-toolkit，在 `data/ayakaleaf-toolkit/` 安装原生命令、编排模板和说明。空站首次 `bin/up` 调用内层 `bin/init`。共享的 `images.lock` 以外层为准，实际镜像由生成的 Compose 覆盖文件指定。门户接入、实例 UUID、Nginx、数据库编排、日志轮转和账号关联由外层管理。

从旧平铺目录首次切换时，在**更新代码前**用原版执行 `bin/backup` 和 `bin/stop`，核对冷备后再更新外层并运行 `bin/up`。旧数据目录在同一文件系统内移动。原有 Redis 实例保留 RDB，新装实例启用 AOF。不要提前创建内层目录。原版冷备需搭配原版工具恢复。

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

导航栏默认从同一站点的 `/logo` 加载随包提供的 PNG。自定义图片请放到 `data/ayakaleaf-toolkit/config/logo.png`，大小不超过 4 MiB，不能使用软链接。外层执行 `bin/plan`、`bin/up` 后，Nginx 只提供该实例的图片副本，不开放配置目录。删除自定义文件再执行 `bin/up` 可恢复内置图片。若 `variables.env` 已指定其他图片地址，保留该设置，使用本站图片时可改为 `OVERLEAF_HEADER_IMAGE_URL=/logo`。

需要 HTTP/3 时，在外层 `config.yaml` 顶层加上 `http3: true`，确认 Nginx 支持 HTTP/3 且 UDP 443 可达，然后运行 `bin/up`。默认关闭，关闭时设为 `false` 或移除该字段后重新执行 `bin/up`。TCP 443 和 HTTP/2 保持可用。使用支持对应协议的 curl 从客户端核对直连站点。

```sh
curl --http2 -fsS -o /dev/null -w '%{http_version} %{http_code}\n' https://overleaf.example.org/logo
curl --http3-only -fsS -o /dev/null -w '%{http_version} %{http_code}\n' https://overleaf.example.org/logo
```

## 组件参考

[Ayakaleaf 手册](https://github.com/adm-cube-infra/Ayakaleaf/blob/cube-server-pro/Deploy.md) · [Ayakaleaf-toolkit 手册](https://github.com/adm-cube-infra/Ayakaleaf-toolkit/blob/master/Deploy.md) · [Ayakaleaf-texlive-full 手册](https://github.com/adm-cube-infra/Ayakaleaf-texlive-full/blob/main/Deploy.md)
