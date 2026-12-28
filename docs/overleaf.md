# Overleaf 站点

[部署总览](../Deploy.md) · [命令速查](commands.md) · [故障排查](troubleshooting.md)

在门户添加 Overleaf。首次开放前限制为管理员访问。按 [Web 公共流程](web.md) 安装。新站从管理员网络打开 `/launchpad` 创建首位本地应急管理员。保留可用的独立登录，回到门户核对主机身份并启用。若已有独立站点，先核对原数据库、文件、密钥和备份，切勿以空库初始化来接管旧站。

站点同时部署 Web、Git Bridge、MongoDB、Redis 和账号关联服务。授权后用 `/oidc/login` 登录，创建并保存项目，生成 Git Token 并用 `git ls-remote` 验证。沙箱 TeX Live 镜像和公网入口另行配置。

检查管理后台能区分本地管理员与 Cube ID 管理员。使用普通成员确认项目可见性、分享和协作，再复核 PDF。维护窗口结束后如回到登录页，重新通过 Cube ID 登录并核对原工程。

## Overleaf 的内层 Toolkit

外层按 `versions.lock` 准备 Ayakaleaf-toolkit，在 `data/ayakaleaf-toolkit/` 安装原生命令、编排模板和说明。首次 `bin/up` 调用内层 `bin/init`。共享的 `images.lock` 以外层为准，实际镜像由生成的 Compose 覆盖文件指定。门户接入、实例 UUID、Nginx、数据库鉴权、日志轮转和账号关联由外层管理。

从旧平铺目录首次切换时，在**更新代码前**用原版执行 `bin/backup` 和 `bin/stop`，核对冷备后再更新外层并运行 `bin/up`。旧数据目录在同一文件系统内移动。原有 Redis 实例保留 RDB，新装实例启用 AOF。不要提前创建内层目录。原版冷备需搭配原版工具恢复。

日常启停、更新、卸载、备份和恢复从外层执行，确保边缘服务与门户状态同步。可以进入内层查看原生日志、容器和诊断结果。

```sh
cd data/ayakaleaf-toolkit
bin/docker-compose ps
bin/logs -n 50 web clsi
bin/doctor
```

站点名称、SMTP、模板等写入内层 `config/variables.env`，只允许管理员读取。修改后回到外层运行 `bin/plan`、`bin/up`。先确认生效再备份。认证、数据库等托管参数优先。避免编辑 `overleaf.rc`、`version`、`docker-compose.override.yml`、`bin/` 和 `lib/`，外层会校验这些文件。内层 `MONGO_ENABLED=false` 关闭的是默认无密码初始化，带鉴权的 MongoDB 仍由同一个项目运行。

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
