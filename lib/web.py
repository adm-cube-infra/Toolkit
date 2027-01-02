"""Install one IAM Web application. All persistent application files use ctx.data."""

import contextlib
import copy
import hashlib
import http.client
import ipaddress
import json
import os
import pwd
import re
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import yaml

from container_logs import logging_config

import db_images
import host_identity
import leaf

SERVICE = {"ai": "ai", "overleaf": "sharelatex", "usage": "web"}
TEMPLATES = Path(__file__).resolve().parents[1] / "templates/web"
EDGE = Path("/etc/cube-edge")
NGINX = Path("/etc/nginx/conf.d")
AUTH = Path("/root/.ssh/authorized_keys")
TRUST = Path("/usr/local/sbin/cube-toolkit-web-trust")
TOKEN = r"[a-f0-9]{64}"


def require(ok, message="Web 实例资源归属或配置不符"):
    if not ok:
        raise ValueError(message)


def machine_env():
    return {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("COMPOSE_", "ADM_", "CUBE_", "DOCKER_HOST", "DOCKER_CONTEXT"))
    }


def run(*args, **kw):
    kw.setdefault("env", machine_env())
    return subprocess.run(args, check=True, text=True, **kw)


def output(*args, **kw):
    return run(*args, stdout=subprocess.PIPE, **kw).stdout.strip()


def put(path, value, mode=0o600, gid=None):
    path.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
    require(path.resolve() == path and not path.is_symlink(), f"拒绝链接路径 {path}")
    if isinstance(value, str):
        value = value.encode()
    if path.exists() and path.read_bytes() == value:
        path.chmod(mode)
        if gid is not None:
            os.chown(path, 0, gid)
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="wb", delete=False) as f:
        f.write(value)
        if gid is not None:
            os.fchown(f.fileno(), 0, gid)
        os.fchmod(f.fileno(), mode)
    Path(f.name).replace(path)


def secret(path, mode=0o600, gid=None):
    if not path.exists():
        put(path, secrets.token_hex(32), mode, gid)
    value = path.read_text().strip()
    require(path.resolve() == path and re.fullmatch(TOKEN, value), f"无效密钥 {path}")
    return value


def template(name, **values):
    return re.sub(r"@([A-Z]+)@", lambda m: str(values[m[1]]), (TEMPLATES / name).read_text())


def host(name):
    require(
        len(name) <= 253
        and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in name.split(".")),
        "主机名无效",
    )
    return name


def public_key(text):
    key = " ".join(text.split()[:2])
    require(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", key), "SSH 主机公钥无效")
    return key


def host_key():
    return public_key(Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text())


def project(ctx):
    return ctx.data / ("cluster" if ctx.kind == "usage" else "app")


def name(ctx):
    return "cube-" + ctx.instance


def prefix_for(ctx):
    app = {"overleaf": "ayakaleaf", "ai": "ai", "usage": "usage"}[ctx.kind]
    return f"cube-{app}-{ctx.instance}"


def container(ctx, service):
    role = {"sharelatex": "web", "ai": "web", "db": "mysql"}.get(service, service)
    return f"{prefix_for(ctx)}-{role}"


def compose(ctx, *args, **kw):
    if leaf.active(ctx):
        return run(*leaf.command(ctx, *args), cwd=leaf.root(ctx), **kw)
    return run("docker", "compose", *args, cwd=project(ctx), **kw)


def compose_output(ctx, *args):
    if leaf.active(ctx):
        return output(*leaf.command(ctx, *args), cwd=leaf.root(ctx))
    return output("docker", "compose", *args, cwd=project(ctx))


def check_config(ctx):
    if ctx.kind == "overleaf":
        require(type(ctx.config.get("http3", False)) is bool, "http3 必须为布尔值")
        if ctx.config.get("http3") and shutil.which("nginx"):
            require("--with-http_v3_module" in output("nginx", "-V", stderr=subprocess.STDOUT),
                    "当前 Nginx 不支持 HTTP/3，请关闭 http3 或安装支持 QUIC 的版本")
        require(type(ctx.config.get("sandboxed_compiles", False)) is bool,
                "sandboxed_compiles 必须为布尔值")
    uri = urlsplit(ctx.config["portal"])
    require(
        uri.scheme == "https"
        and uri.hostname
        and not uri.username
        and not uri.query
        and not uri.fragment
        and uri.path in ("", "/"),
        "门户必须为 HTTPS 站点",
    )
    host(uri.hostname)
    tls = ctx.config["tls"]
    for k in ("certificate", "private_key"):
        require(
            re.fullmatch(r"(/[A-Za-z0-9._-]+)+", tls[k]) and Path(tls[k]).is_file(), "缺少 HTTPS 证书或私钥"
        )
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(tls["certificate"], tls["private_key"])
    require(1 <= int(ctx.config.get("ssh_port", 22)) <= 65535)


def check(ctx):
    check_config(ctx)
    if "web" in ctx.state and not ctx.state.get("recovery_pending"):
        require(not ctx.state["web"].get("removing"), "请先完成实例移除")
        verify(ctx)


def api(ctx, operation, **values):
    uri = urlsplit(ctx.config["portal"])
    ca = ctx.config.get("ca")
    trust = ssl.create_default_context()
    if ca:
        trust.load_verify_locations(cadata=ca)
    base = EDGE / ctx.state.get("web", {}).get("site", "no-site")
    if (base / "trust.pem").is_file() and operation != "claim":
        trust = ssl.create_default_context(cafile=str(base / "trust.pem"))
    with contextlib.closing(
        http.client.HTTPSConnection(uri.hostname, uri.port, context=trust, timeout=90, source_address=("0.0.0.0", 0))
    ) as conn:
        body = dict(op=operation, instance=ctx.instance, **values)
        conn.request("POST", "/cube-toolkit/", json.dumps(body), {"Content-Type": "application/json"})
        resp = conn.getresponse()
        require(resp.status == 200, f"门户 {operation} 失败 (HTTP {resp.status})")
        result = json.loads(resp.read(1048576))
        require(operation == "claim" or result.get("ok") is True, f"门户 {operation} 未确认")
        return result


def claim(ctx):
    app = ctx.data / "app"
    path = app / "registration.json"
    info = json.loads(path.read_bytes()) if path.exists() else None
    token = ctx.config.get("token")
    if info is None or token and info.get("token_hash") != hashlib.sha256(token.encode()).hexdigest():
        require(token, "请从门户重新下载同一实例的接入配置")
        req = {"token": token, "host_key": host_key()}
        if info:
            req["previous"] = info["receipt"]
        reply = api(ctx, "claim", **req)
        require(reply["instance"] == ctx.instance and reply["kind"] == ctx.kind)
        d = reply.pop("credentials")
        validate(ctx, reply, d)
        if info:
            original = json.loads((app / "access.json").read_bytes())
            require(
                d["client_id"] == original["client_id"] and original["instance"] == ctx.instance,
                "恢复时站点标识不符",
            )
        reply["token_hash"] = hashlib.sha256(token.encode()).hexdigest()
        put(app / "access.json", json.dumps(d))
        put(path, json.dumps(reply))
        info = reply
    d = json.loads((app / "access.json").read_bytes())
    validate(ctx, info, d)
    return info, d


def validate(ctx, info, d):
    site = d["client_id"]
    r = d["receiver"]
    require(re.fullmatch(ctx.kind + "[a-f0-9]{20}", site))
    require(info["kind"] == ctx.kind and d["instance"] == info["instance"] == ctx.instance == r["instance"])
    require(
        r["site"] == site
        and set(r["clients"]) == {ctx.kind}
        and r["bind"] == "127.0.0.1"
        and "targets" not in r
    )
    require(urlsplit(r["logout"]).scheme == "https" and urlsplit(r["logout"]).hostname)
    require(info["origin"].rstrip("/") == "https://" + host(d["CUBE_INTERNAL_HOST"]))
    if d.get("CUBE_EXTERNAL_HOST"):
        host(d["CUBE_EXTERNAL_HOST"])
    internal = host(info["internal_domain"])
    host(info["external_domain"])
    require(re.fullmatch(r"(?:-[a-z0-9-]{1,24})?", info["host_suffix"]))
    require(
        d["issuer"] == "https://id" + info["host_suffix"] + "." + internal + "/application/o/" + site + "/"
    )
    ipaddress.IPv4Address(info["management_ip"])
    public_key(info["web_pub"])
    keys = [d["client_secret"], d["binding_token"], r["push"], r["clients"][ctx.kind]]
    if ctx.kind == "usage":
        keys.append(d["summary_token"])
    require(len(set(keys)) == len(keys) and all(re.fullmatch(TOKEN, key) for key in keys))


def image(ctx, key, source=None):
    if source is None:
        ref = ctx.images[key]
        require(re.search(r"@sha256:[a-f0-9]{64}$", ref), "缺少锁定镜像")
        if subprocess.run(
            ["docker", "image", "inspect", ref],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode:
            run("docker", "pull", ref)
    else:
        prefix = prefix_for(ctx) + "-" + key + ":"
        args = []
        mirror = os.environ.get("CUBE_DEBIAN_MIRROR") if key == "bindings" else None
        if mirror:
            require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", mirror), "Debian 镜像站只填写主机名")
            args = ["--build-arg", "DEBIAN_MIRROR=" + mirror]
        run("docker", "build", *args, "-t", prefix + "local", source)
        image_id = output("docker", "image", "inspect", prefix + "local", "--format", "{{.Id}}")
        require(re.fullmatch("sha256:" + TOKEN, image_id))
        ref = prefix + image_id.removeprefix("sha256:")
        run("docker", "tag", image_id, ref)
    if source is None:
        locked = dict(line.split() for line in (ctx.root / "images.lock").read_text().splitlines())
        if ref in locked:
            revision = output(
                "docker",
                "image",
                "inspect",
                ref,
                "--format",
                '{{index .Config.Labels "org.opencontainers.image.revision"}}',
            )
            require(revision == locked[ref], "镜像源码标签不符")
    arch = output("docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}")
    require(
        arch in ("linux/arm64", "linux/amd64")
        and output("docker", "image", "inspect", ref, "--format", "{{.Os}}/{{.Architecture}}") == arch,
        "镜像架构不匹配",
    )
    return ref


def lock_database_images(ctx):
    """Keep the original references and pin resolved digests for every future boot."""
    images = ctx.state.get("standalone_images", {})
    if not images:
        return
    pinned = ctx.state.setdefault("database_images", {})
    for key, original in images.items():
        ref = pinned.get(key, original)
        result = subprocess.run(["docker", "image", "inspect", ref, "--format", "{{json .RepoDigests}}"],
                                capture_output=True, text=True)
        if result.returncode:
            print("拉取旧站数据库镜像", ref, flush=True)
            run("docker", "pull", ref)
        if key in pinned:
            continue
        digests = json.loads(output("docker", "image", "inspect", ref, "--format", "{{json .RepoDigests}}")) or []
        repo = ref.split("@")[0]
        if ":" in repo.rsplit("/", 1)[-1]:
            repo = repo.rsplit(":", 1)[0]
        def normalized(name):
            return name.removeprefix("docker.io/").removeprefix("library/")
        candidates = [d for d in digests if normalized(d.split("@")[0]) == normalized(repo)
                      and re.fullmatch(r".+@sha256:[a-f0-9]{64}", d)]
        require(candidates, "旧站镜像缺少可恢复的仓库摘要，请先核对镜像并拉取 " + ref)
        pinned[key] = ref if "@" in ref else candidates[0]
        ctx.save()
        print("已固定", key, pinned[key], flush=True)


def prepare(ctx):
    missing = []
    for binary, packages in {
        "docker": ["docker.io", "docker-cli"],
        "nginx": ["nginx"],
        "git": ["git"],
        "openssl": ["openssl"],
        "sshd": ["openssh-server"],
    }.items():
        if not shutil.which(binary):
            missing.extend(packages)
    if (
        "docker.io" in missing
        or subprocess.run(["docker", "compose", "version"], check=False, capture_output=True).returncode
    ):
        missing.append("docker-compose")
    if ctx.config.get("build") and (
        "docker.io" in missing
        or subprocess.run(["docker", "buildx", "version"], check=False, capture_output=True).returncode
    ):
        missing.append("docker-buildx")
    if subprocess.run(["dpkg", "-s", "python3-cryptography"], check=False, capture_output=True).returncode:
        missing.append("python3-cryptography")
    if missing:
        old = os.umask(0o022)
        try:
            run("apt-get", "update")
            run(
                "apt-get",
                "install",
                "-y",
                "--no-install-recommends",
                "ca-certificates",
                *missing,
                env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"},
            )
        finally:
            os.umask(old)
    run("systemctl", "enable", "--now", "docker", "nginx", "ssh")
    run("docker", "compose", "version")
    if ctx.kind in ("usage", "ai"):
        mysql = db_images.image(ctx, "mysql")
        if subprocess.run(["docker", "image", "inspect", mysql], capture_output=True).returncode:
            run("docker", "pull", mysql)
    edge = ctx.source("Portal") / "edge"
    refs = {}
    build = ctx.config.get("build", False)
    if ctx.kind != "usage":
        refs["bindings"] = image(ctx, "bindings", edge / "binding-site")
    if ctx.kind == "overleaf":
        ctx.source(leaf.REPO)
        lock_database_images(ctx)
        with tempfile.TemporaryDirectory() as tmp:
            if build:
                run(
                    "bash",
                    ".github/prepare-cube.sh",
                    cwd=ctx.source("Ayakaleaf"),
                    env={**os.environ, "RUNNER_TEMP": tmp},
                )
            for key in ("ayakaleaf", "git-bridge"):
                refs[key] = image(ctx, key, Path(tmp) / ("cube-" + key) if build else None)
    else:
        src = ctx.source("Usage") if ctx.kind == "usage" else ctx.source("AI") if build else None
        refs[ctx.kind] = image(ctx, ctx.kind, src if build else None)
    ctx.state["web_images"] = refs
    ctx.save()


def service(image_ref, volumes, port=None, target=None, **values):
    if port:
        values["ports"] = [f"127.0.0.1:{port}:{target}"]
    return dict(image=image_ref, volumes=volumes, restart="unless-stopped", **values)


def browser(info, d):
    return dict(
        CUBE_INSTANCE_UUID=d["instance"],
        CUBE_INTERNAL_DOMAIN=info["internal_domain"],
        CUBE_EXTERNAL_DOMAIN=info["external_domain"],
        CUBE_HOST_SUFFIX=info["host_suffix"],
        CUBE_INTERNAL_HOST=d["CUBE_INTERNAL_HOST"],
        CUBE_EXTERNAL_HOST=d.get("CUBE_EXTERNAL_HOST", ""),
    )


def render_app(ctx, info, d):
    app = project(ctx)
    refs = ctx.state["web_images"]
    web = ctx.state["web"]
    ports = web["ports"]
    site = d["client_id"]
    base = EDGE / site
    id_host = urlsplit(d["issuer"]).hostname
    extra_hosts = {id_host: info["management_ip"]}
    put(app / "instance_uuid", ctx.instance)
    instance_key = secret(app / "instance_key")
    put(app / "binding", site + " " + d["binding_token"])
    bindings = service(
        refs["bindings"],
        [f"./{k}:/run/{k}:ro" for k in ("binding", "instance_uuid", "instance_key")],
        ports["bindings"],
        8080,
        read_only=True,
    )
    services = {"bindings": bindings}
    volumes = [f"{base}/trust.pem:/cube.crt:ro"]
    if ctx.kind == "ai":
        secret_files = {
            "SQL_DSN": "mysql-dsn",
            "CUBE_INSTANCE_KEY": "instance_key",
            "SESSION_SECRET": "session",
            "CRYPTO_SECRET": "crypto",
            "CUBE_SLO_TOKEN": "slo",
        }
        for k in ("session", "crypto"):
            secret(app / k)
        cfg = dict(
            environment=dict(
                **browser(info, d),
                HOST="0.0.0.0",
                PORT=3000,
                DEFAULT_LANGUAGE="zh-CN",
                TZ="Asia/Shanghai",
                CUBE_V1_ONLY_RATE_LIMIT=True,
                SQL_MAX_IDLE_CONNS=8,
                SQL_MAX_OPEN_CONNS=64,
                SSL_CERT_FILE="/cube.crt",
                CUBE_STATUS_SOCKET="/cube/status.sock",
                CUBE_SLO_SOCKET="/cube/slo.sock",
            ),
            defaults=dict(
                system_name="Cube AI",
                password_registration=False,
                requests_per_minute=600,
                oidc=dict(
                    client_id=site,
                    display_name="Cube ID",
                    client_secret_file="/run/secrets/oidc",
                    base_url="https://" + id_host + "/application/o",
                ),
            ),
            secret_files={k: "/run/secrets/" + v for k, v in secret_files.items()},
        )
        secret(app / "mysql-root", 0o444)
        password = secret(app / "mysql-user", 0o444)
        put(app / "mysql-dsn", f"cube_ai:{password}@tcp(db:3306)/cube_ai?charset=utf8mb4&parseTime=true&loc=UTC&time_zone=%27%2B00%3A00%27")
        put(app / "mysql-binding", f"mysql+pymysql://cube_ai:{password}@db:3306/cube_ai?charset=utf8mb4")
        services["db"] = service(
            db_images.image(ctx, "mysql"),
            [f"{ctx.data}/mysql:/var/lib/mysql", "./mysql-root:/run/mysql-root:ro",
             "./mysql-user:/run/mysql-user:ro"],
            environment=dict(MYSQL_ROOT_PASSWORD_FILE="/run/mysql-root", MYSQL_ROOT_HOST="localhost",
                             MYSQL_USER="cube_ai", MYSQL_PASSWORD_FILE="/run/mysql-user", MYSQL_DATABASE="cube_ai",
                             TZ="Asia/Shanghai"),
            command=["--default-time-zone=+08:00", "--character-set-server=utf8mb4",
                     "--collation-server=utf8mb4_bin", "--mysqlx=OFF", "--binlog-expire-logs-seconds=604800",
                     "--max-binlog-size=67108864"],
            healthcheck=dict(test=["CMD-SHELL", "mysqladmin ping --protocol=tcp -h 127.0.0.1 --silent"],
                             interval="3s", timeout="3s", retries=45),
        )
        put(app / "config.yaml", yaml.safe_dump(cfg))
        volumes.extend(f"./{k}:/run/secrets/{k}:ro" for k in ("oidc", *secret_files.values()))
        volumes.extend(
            [
                "./config.yaml:/etc/cube-ai.yaml:ro",
                f"/var/lib/cube-edge-{site}/local:/cube:ro",
                f"{ctx.data}/ai:/data",
            ]
        )
        bindings["volumes"].append("./mysql-binding:/run/mysql-binding:ro")
        bindings["environment"] = {"CUBE_AI_SQL_URL_FILE": "/run/mysql-binding"}
        bindings["depends_on"] = {"db": {"condition": "service_healthy"}}
        services["ai"] = service(
            refs["ai"],
            volumes,
            ports["port"],
            3000,
            extra_hosts=extra_hosts,
            environment={"CUBE_CONFIG": "/etc/cube-ai.yaml"},
            depends_on={"db": {"condition": "service_healthy"}},
        )
    else:
        leaf.install(ctx, put, run)
        storage = leaf.root(ctx) / "data"
        resolved = ctx.state.get("database_images", {})
        if ctx.state.get("standalone_images"):
            require(set(resolved) == {"mongo", "redis"}, "迁入镜像未就绪，请重新执行 bin/up")
        native = web.get("native_mongo")
        mongo_url = "mongodb://mongo/sharelatex?replicaSet=overleaf"
        if not native:
            mongo = secret(app / "mongo-app")
            root = secret(app / "mongo-root", 0o444)
            require(mongo != root)
            secret(app / "mongo-key")
            os.chown(app / "mongo-key", 999, 999)
            mongo_url = f"mongodb://leaf:{mongo}@mongo/sharelatex?replicaSet=overleaf"
        redis = secret(app / "redis-pass")
        put(app / "redis.conf", "requirepass " + redis + "\n", 0o444)
        db_env = dict(
            OVERLEAF_MONGO_URL=mongo_url,
            OVERLEAF_REDIS_HOST="redis",
            REDIS_HOST="redis",
            REDIS_PASSWORD=redis,
            OVERLEAF_REDIS_PASS=redis,
        )
        bindings["environment"] = db_env
        if native:
            services["mongo"] = service(resolved.get("mongo", db_images.image(ctx, "mongo")), [f"{storage}/mongo:/data/db", f"{storage}/mongo-config:/data/configdb"],
                                        command=["--replSet", "overleaf", "--bind_ip_all", "--wiredTigerCacheSizeGB", "0.3"])
        else:
            services["mongo"] = service(
                db_images.image(ctx, "mongo"),
                [
                    f"{storage}/mongo:/data/db",
                    f"{storage}/mongo-config:/data/configdb",
                    "./mongo-key:/mongo-key:ro",
                    "./mongo-root:/mongo-root:ro",
                    "./mongo-app:/mongo-app:ro",
                ],
                command=[
                    "--replSet",
                    "overleaf",
                    "--keyFile",
                    "/mongo-key",
                    "--bind_ip_all",
                    "--wiredTigerCacheSizeGB",
                    "0.3",
                ],
                environment=dict(
                    MONGO_INITDB_ROOT_USERNAME="root", MONGO_INITDB_ROOT_PASSWORD_FILE="/mongo-root"
                ),
            )
        services["redis"] = service(
            resolved.get("redis", db_images.image(ctx, "redis")),
            ["./redis.conf:/redis.conf:ro"],
            command=["redis-server", "/redis.conf", "--appendonly", "no" if web.get("legacy_rdb") else "yes"],
        )
        hostname = d["CUBE_INTERNAL_HOST"]
        extra_hosts[hostname] = web["ip"]
        provider = "https://" + id_host + "/application/o/"
        env = dict(
            **browser(info, d),
            EXTERNAL_AUTH="oidc",
            OVERLEAF_ALLOW_PUBLIC_REGISTRATION="false",
            OVERLEAF_REQUIRE_REGISTRATION_NAME="true",
            OVERLEAF_CONFIG_SERVER_PRO="true",
            OVERLEAF_SITE_URL="https://" + hostname,
            OVERLEAF_OIDC_PROVIDER_NAME="Cube ID",
            OVERLEAF_OIDC_ISSUER=d["issuer"],
            OVERLEAF_OIDC_AUTHORIZATION_URL=provider + "authorize/",
            OVERLEAF_OIDC_LOGOUT_URL=d["issuer"] + "end-session/",
            OVERLEAF_OIDC_TOKEN_URL=provider + "token/",
            OVERLEAF_OIDC_USER_INFO_URL=provider + "userinfo/",
            OVERLEAF_OIDC_CLIENT_ID=site,
            OVERLEAF_OIDC_CLIENT_SECRET=d["client_secret"],
            CUBE_STATUS_URL=f"https://{hostname}:{ports['adapter']}",
            CUBE_TOKEN=d["receiver"]["clients"]["overleaf"],
            CUBE_INSTANCE_KEY=instance_key,
            CUBE_ENABLED="true",
            CUBE_PROVIDER_ID="oidc",
            CUBE_TLS_SPKI_SHA256="",
            CUBE_TIMEOUT_MS=5000,
            CUBE_SYNC_MS=30000,
            CUBE_RECHECK_MS=10000,
            OVERLEAF_INVITE_TOKEN_SECRET=secret(app / "invite"),
            OVERLEAF_SESSION_SECRET=secret(app / "session"),
            GIT_BRIDGE_ENABLED="true",
            GIT_BRIDGE_HOST="git-bridge",
            GIT_BRIDGE_PORT=8000,
        )
        local_env = (leaf.root(ctx) / "config/variables.env").read_text()
        if web.get("importing"):
            web["preserve_invite"] = True
        if web.get("preserve_invite"):
            env.pop("OVERLEAF_INVITE_TOKEN_SECRET")
        if not re.search(r"(?m)^[ \t]*(?:export[ \t]+)?OVERLEAF_HEADER_IMAGE_URL[ \t]*=", local_env):
            env["OVERLEAF_HEADER_IMAGE_URL"] = "/logo"
        if not re.search(r"(?m)^[ \t]*(?:export[ \t]+)?OVERLEAF_SITE_LANGUAGE[ \t]*=", local_env):
            env["OVERLEAF_SITE_LANGUAGE"] = "zh-CN"
        # Base mounts, ports, Git Bridge and optional sandbox wiring come from
        # the pinned native Toolkit. Keep Cube settings above user env_file.
        services["sharelatex"] = dict(
            image=refs["ayakaleaf"], volumes=volumes, extra_hosts=extra_hosts,
            environment=dict(**env, **db_env, OVERLEAF_BEHIND_PROXY="true",
                             OVERLEAF_SECURE_COOKIE="true", NODE_EXTRA_CA_CERTS="/cube.crt"),
        )
        services["git-bridge"] = dict(
            image=refs["git-bridge"],
            # The slim JVM image does not ship system zoneinfo.
            volumes=["/usr/share/zoneinfo/Asia/Shanghai:/usr/share/zoneinfo/Asia/Shanghai:ro"],
            environment={"GIT_BRIDGE_USER_PASSWORD_ENABLED": "false",
                         "GIT_BRIDGE_JVM_ARGS": "-Duser.timezone=Asia/Shanghai -Xms32m -Xmx384m -XX:+ExitOnOutOfMemoryError"},
        )
        for entry in services.values():
            entry["restart"] = "unless-stopped"
            if "volumes" in entry:
                entry["volumes"] = [str(app / v[2:]) if v.startswith("./") else v for v in entry["volumes"]]
    write_compose(ctx, services)


def write_compose(ctx, services):
    for key, entry in services.items():
        entry["labels"] = {"org.cube.instance": ctx.instance, "org.cube.owner": ctx.state["owner"]}
        entry.setdefault("environment", {})["TZ"] = "Asia/Shanghai"
        if key == "db" and "command" in entry:
            entry["command"] = ["--default-time-zone=+08:00" if arg.startswith("--default-time-zone=")
                                else arg for arg in entry["command"]]
        entry["container_name"] = container(ctx, key)
        entry["logging"] = logging_config()
    data = dict(
        name=name(ctx),
        services=services,
        networks={
            "default": {"labels": {"org.cube.instance": ctx.instance, "org.cube.owner": ctx.state["owner"]}}
        },
    )
    dest = (leaf.root(ctx) / "config/docker-compose.override.yml" if leaf.active(ctx)
            else project(ctx) / "compose.yaml")
    put(dest, yaml.safe_dump(data, sort_keys=False))


def render_usage(ctx, info, d):
    app = ctx.data / "app"
    src = ctx.source("Usage")
    site = d["client_id"]
    ports = ctx.state["web"]["ports"]
    unified = ctx.data / "unified"
    config = yaml.safe_load((src / "config.example.yaml").read_text())
    config["site"] = {k: info[k] for k in config["site"]}
    config["footer_text"] = ctx.config.get("footer_text", "")
    config["web"].update(
        project=name(ctx),
        host=d["CUBE_INTERNAL_HOST"],
        external_host=d.get("CUBE_EXTERNAL_HOST", ""),
        port=ports["port"],
        etc=str(unified),
        release="cluster",
    )
    config["database"].update(port=ports["db"], data=str(ctx.data / "mysql"),
                              image=db_images.image(ctx, "mysql"))
    config["cube"].update(
        instance=ctx.instance,
        client=site,
        issuer_slug=site,
        ca_path=str(EDGE / site / "trust.pem"),
        edge_path=f"/var/lib/cube-edge-{site}/local",
        slo_token_file=str(app / "slo"),
        oidc_secret_file=str(app / "oidc"),
        binding_token_file=str(app / "bindings"),
        summary_token_file=str(app / "summary"),
    )
    config["collector"]["discover_active_uids"] = True
    put(app / "bindings", d["binding_token"])
    put(app / "summary", d["summary_token"])
    put(app / "config.yaml", yaml.safe_dump(config, allow_unicode=True))
    cluster = project(ctx)
    with tempfile.TemporaryDirectory(dir=ctx.data) as tmp:
        fresh = Path(tmp) / "cluster"
        run("python3", src / "configure.py", "--config", app / "config.yaml", "--output", fresh)
        shutil.copytree(fresh, cluster, dirs_exist_ok=True)
    put(cluster / ".toolkit-instance", ctx.instance)
    for k in ("oidc", "iam-summary", "iam-bindings"):
        put(unified / "secrets" / k, (cluster / "secrets" / k).read_text(), 0o440, 10001)
    for k in ("portal", "report", "monitor", "csrf", "instance-key"):
        secret(unified / "secrets" / k, 0o440, 10001)
    secret(unified / "secrets/root", 0o444)
    services = yaml.safe_load((cluster / "compose.yaml").read_text())["services"]
    services["db"]["volumes"][0] = f"{ctx.data}/mysql:/var/lib/mysql"
    services["web"].pop("build")
    services["web"].update(
        image=ctx.state["web_images"]["usage"],
        extra_hosts={urlsplit(d["issuer"]).hostname: info["management_ip"]},
    )
    write_compose(ctx, services)
    env = cluster / ".env"
    put(env, env.read_text().replace("compose.cube.yaml", "compose.override.yaml"))
    inventory = cluster / "applications.json"
    if not inventory.exists() or "nodes" in info:
        rows = []
        before = {r["id"]: r for r in json.loads(inventory.read_text())} if inventory.exists() else {}
        for node in info.get("nodes", []):
            alias = node["id"]
            require(re.fullmatch("c[1-9][0-9]{0,2}", alias))
            require(str(UUID(node["instance"])) == node["instance"])
            require(re.fullmatch(TOKEN, node["collector"]))
            ipaddress.IPv4Address(node["host"])
            old = before.pop(alias, None)
            require(
                not old or old["instance"] == node["instance"] and not old.get("retired"),
                "采集节点 UUID 已变更或已退役",
            )
            put(ctx.data / alias / "stream.pub", public_key(node["stream_pub"]) + "\n")
            put(ctx.data / alias / "secrets/collector", node["collector"])
            rows.append({k: node[k] for k in ("id", "instance", "host", "title", "usageGid")})
            if node.get("paused"):
                rows[-1]["toolkit_detached"] = True
            elif old and (old.get("toolkit_paused") or old.get("toolkit_resume")):
                rows[-1]["toolkit_resume"] = True
        for old in before.values():
            if not old.get("retired"):
                old["toolkit_paused"] = True
                old.pop("toolkit_resume", None)
            rows.append(old)
        put(inventory, json.dumps(rows))
    run("python3", "scripts/topology.py", "render", cwd=cluster)


def reject_mounts(path):
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        mount = Path(line.split()[4])
        require(not mount.is_relative_to(path), f"系统资源下存在额外挂载 {mount}")


def stamp(path):
    require(path.resolve() == path and not path.is_symlink(), f"路径被替换 {path}")
    stat = path.stat()
    return [stat.st_dev, stat.st_ino]


def manifest(ctx):
    web = ctx.state["web"]
    site = web["site"]
    unit = "cube-edge-" + site
    return (
        EDGE / site,
        Path("/var/lib") / unit,
        Path("/usr/local/lib") / (unit + ".py"),
        Path("/etc/systemd/system") / (unit + ".service"),
        NGINX / (name(ctx) + ".conf"),
    )


def public_files(ctx):
    if ctx.kind == "overleaf":
        return (NGINX / (name(ctx) + "-logo.png"),)
    return ()


def files(ctx):
    if leaf.active(ctx):
        return list(leaf.managed(ctx))
    p = project(ctx)
    return [
        p / f
        for f in (
            ("compose.yaml", "compose.cube.yaml", "compose.override.yaml", ".env")
            if ctx.kind == "usage"
            else ("compose.yaml",)
        )
    ]


def digest(path):
    require(path.resolve() == path and path.is_file())
    return hashlib.sha256(path.read_bytes()).hexdigest()


def owned(ctx, meta):
    labels = meta or {}
    return (
        labels.get("org.cube.instance") == ctx.instance
        and labels.get("org.cube.owner") == ctx.state["owner"]
        and labels.get("com.docker.compose.project") == name(ctx)
    )


def reconcile_retired_mounts(ctx, web, path):
    """A signed Usage retirement may only remove that node's live mount."""
    cluster = project(ctx)
    require(digest(cluster / "compose.cube.yaml") == web["files"][str(cluster / "compose.cube.yaml")])
    rows = json.loads((cluster / "applications.json").read_text())
    expected = web["mounts"]["web"]
    copy = dict(expected)
    text = (cluster / "compose.cube.yaml").read_text().rstrip() + "\n"
    for row in rows:
        alias = row["id"]
        require(re.fullmatch(r"c[1-9][0-9]{0,2}", alias))
        target = "/run/adm-live/" + alias
        if row.get("retired"):
            copy.pop(target, None)
        elif not row.get("toolkit_paused"):
            home = "/home/cu" + ctx.instance.replace("-", "")[:16] + alias + "/live"
            require(expected.get(target) == [home, False])
            text += f"      - {home}:{target}:ro\n"
    require(path.read_text() == text and len(copy) < len(expected), "采集挂载清单异常")
    web["mounts"]["web"] = copy
    web["files"][str(path)] = digest(path)


def verify(ctx):
    """Check actual mounts, even after remove and before final purge."""
    web = ctx.state.get("web", {})
    if leaf.active(ctx):
        folder = leaf.root(ctx)
        env = folder / "config/variables.env"
        require(env.resolve() == env and env.is_file() and env.stat().st_nlink == 1,
                "内层 variables.env 缺失或路径异常")
        require(not any(os.path.lexists(folder / path) for path in (".env", "lib/.env", "config/.env")),
                "内层 Toolkit 不支持额外 .env")
    p = project(ctx)
    unmanaged = ["compose.override.yml", "docker-compose.override.yml", "docker-compose.override.yaml"]
    if ctx.kind != "usage":
        unmanaged.extend(["compose.override.yaml", ".env"])
    require(not any((p / f).exists() or (p / f).is_symlink() for f in unmanaged), "存在未登记的 Compose 配置")
    for path, saved in web.get("dirs", {}).items():
        require(stamp(Path(path)) == saved, "实例数据目录已替换 " + path)
    for path, saved in list(web.get("files", {}).items()):
        actual = digest(Path(path))
        if actual != saved and ctx.kind == "usage" and Path(path) == project(ctx) / "compose.override.yaml":
            reconcile_retired_mounts(ctx, web, Path(path))
            continue
        require(actual == saved, "部署文件已更改 " + path)
    if web:
        require(re.fullmatch(ctx.kind + "[a-f0-9]{20}", web["site"]))
        for path in (*manifest(ctx), *public_files(ctx)):
            if str(path) in web.get("system", {}) and str(path) in web.get("hashes", {}):
                require(digest(path) == web["hashes"][str(path)], "系统集成配置已修改 " + str(path))
            if path.exists() or path.is_symlink():
                reject_mounts(path)
                require(
                    web.get("system", {}).get(str(path)) == stamp(path), "系统资源未登记或被替换 " + str(path)
                )
        for user, record in web.get("users", {}).items():
            entry = pwd.getpwnam(user)
            require(entry.pw_uid == record["uid"] and entry.pw_gecos == ctx.instance)
            if "home" in record:
                home = Path("/home") / user
                reject_mounts(home)
                require(entry.pw_dir == str(home) and stamp(home) == record["home"])
                require(not any(p.is_symlink() or p.is_mount() for p in (home / ".ssh", home / "live")))
        for path, expected in web.get("data_keys", {}).items():
            require(digest(Path(path)) == expected, "实例数据密钥丢失或不符 " + path)
    inspect_docker(ctx, web)


def inspect_docker(ctx, web):
    expected = web.get("mounts", {})
    ids = output("docker", "ps", "-aq", "--no-trunc").split()
    ours = set()
    for row in json.loads(output("docker", "inspect", *ids)) if ids else []:
        labels = row["Config"].get("Labels") or {}
        if labels.get("com.docker.compose.project") != name(ctx):
            if "com.docker.compose.project" not in labels and leaf.idle_compile(ctx, row):
                continue
            for mount in row["Mounts"]:
                if not mount.get("Source"):
                    continue
                src = Path(mount["Source"]).resolve()
                require(
                    not src.is_relative_to(ctx.data) and not ctx.data.is_relative_to(src),
                    "其他容器引用本实例数据 " + row["Name"],
                )
            require(
                not row["Name"].startswith(("/" + name(ctx) + "-", "/" + prefix_for(ctx) + "-")),
                "容器同名冲突",
            )
            continue
        key = labels["com.docker.compose.service"]
        allowed = {"/" + container(ctx, key)}
        if not web.get("typed_names"):
            allowed.add(f"/{name(ctx)}-{key}-1")
        require(
            owned(ctx, labels) and key in expected and row["Name"] in allowed,
            "容器归属不符 " + row["Name"],
        )
        ours.add(row["Id"])
        actual = {}
        for m in row["Mounts"]:
            if m["Type"] == "tmpfs":
                continue
            require(m["Type"] == "bind", "出现未登记卷 " + m["Destination"])
            actual[m["Destination"]] = [m["Source"], m["RW"]]
            source = Path(m["Source"])
            require(source.resolve() == source, "挂载路径含链接")
            if row["State"]["Running"] and m["RW"]:
                require(
                    (
                        Path("/proc") / str(row["State"]["Pid"]) / "root" / m["Destination"].lstrip("/")
                    ).samefile(source),
                    "容器实际挂载与登记路径不符",
                )
        require(actual == expected[key], "容器挂载或读写属性不符 " + key)
    net = name(ctx) + "_default"
    if net in output("docker", "network", "ls", "--format", "{{.Name}}").splitlines():
        (meta,) = json.loads(output("docker", "network", "inspect", net))
        require(
            expected and owned(ctx, meta["Labels"]) and set(meta["Containers"] or {}) <= ours,
            "网络归属不明或已有其他容器",
        )
    if ctx.action == "purge":
        require(not ours and not web.get("system") and not web.get("users"), "请先完成实例移除")


def allocate(ctx, d):
    hostname = d["CUBE_INTERNAL_HOST"]
    ips = {v[4][0] for v in socket.getaddrinfo(hostname, 443, socket.AF_INET)}
    require(len(ips) == 1, "站点需解析为唯一内网地址")
    ip = ips.pop()
    with socket.socket() as sock:
        sock.bind((ip, 0))
    require(
        "does match"
        in output(
            "openssl", "x509", "-in", ctx.config["tls"]["certificate"], "-noout", "-checkhost", hostname
        ),
        "证书与站点不符",
    )
    if "web" not in ctx.state:
        ports = {}
        for key in (
            ["port"]
            + (["db"] if ctx.kind == "usage" else ["bindings"])
            + (["adapter"] if ctx.kind == "overleaf" else [])
        ):
            with socket.socket() as sock:
                sock.bind((ip if key == "adapter" else "127.0.0.1", 0))
                ports[key] = sock.getsockname()[1]
        require(len(ports) == len(set(ports.values())), "回环端口冲突，请重试")
        ctx.state["web"] = dict(
            site=d["client_id"], host=hostname, ip=ip, ports=ports, users={}, dirs={}, system={}
        )
        if ctx.kind == "overleaf":
            ctx.state["web"]["native_mongo"] = True
            if "standalone_dirs" in ctx.state:
                ctx.state["web"]["dirs"] = ctx.state.pop("standalone_dirs")
                ctx.state["web"]["importing"] = True
        ctx.save()
    web = ctx.state["web"]
    require(web["site"] == d["client_id"] and web["host"] == hostname and web["ip"] == ip)
    verify(ctx)
    if not web["system"] or ctx.state.get("recovery_pending") and not web.get("mounts"):
        for key, port in web["ports"].items():
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind((ip if key == "adapter" else "127.0.0.1", port))
    paths = {
        "ai": ["mysql", "ai"],
        "usage": ["mysql", "unified", "cluster"],
        "overleaf": [leaf.FOLDER, leaf.FOLDER + "/data",
                     *(leaf.FOLDER + "/data/" + k for k in leaf.DIRS)],
    }[ctx.kind]
    for folder in ["app", *paths]:
        path = ctx.data / folder
        if str(path) not in web["dirs"]:
            if folder != "app":
                require(not path.exists(), "拒绝接管已有目录 " + str(path))
            path.mkdir(exist_ok=True, mode=0o755)
            web["dirs"][str(path)] = stamp(path)
            ctx.save()
    return web


def system_file(ctx, path, value, mode):
    put(path, value, mode)
    ctx.state["web"]["system"][str(path)] = stamp(path)
    ctx.state["web"].setdefault("hashes", {})[str(path)] = digest(path)
    ctx.save()


def user_account(ctx, user, stream=False):
    web = ctx.state["web"]
    if user in web["users"]:
        return
    home = Path("/home") / user
    if stream:
        require(not home.exists() and not home.is_symlink(), "拒绝接管已有采集用户目录")
    run(
        "useradd",
        "-r",
        "-K",
        "SYS_UID_MIN=50000",
        "-K",
        "SYS_UID_MAX=59999",
        "-K",
        "SYS_GID_MIN=50000",
        "-K",
        "SYS_GID_MAX=59999",
        "-M",
        "-s",
        "/bin/sh" if stream else "/usr/sbin/nologin",
        "-d",
        str(home) if stream else "/nonexistent",
        "-c",
        ctx.instance,
        user,
    )
    record = {"uid": pwd.getpwnam(user).pw_uid}
    if stream:
        home.mkdir()
        home.chmod(0o755)
        record["home"] = stamp(home)
    web["users"][user] = record
    ctx.save()


def streams(ctx):
    web = ctx.state["web"]
    for row in json.loads((project(ctx) / "applications.json").read_text()):
        if row.get("retired"):
            continue
        alias = row["id"]
        require(re.fullmatch(r"c[1-9][0-9]{0,2}", alias))
        addr = ipaddress.IPv4Address(row["host"])
        key = public_key((ctx.data / alias / "stream.pub").read_text())
        user = "cu" + ctx.instance.replace("-", "")[:16] + alias
        home = Path("/home") / user
        if row.get("toolkit_paused"):
            if user in web["users"]:
                (home / ".ssh/authorized_keys").unlink(missing_ok=True)
                stop_stream(user, web["users"][user]["uid"])
            continue
        user_account(ctx, user, True)
        (home / ".ssh").mkdir(exist_ok=True)
        (home / ".ssh").chmod(0o755)
        live = home / "live"
        live.mkdir(exist_ok=True)
        os.chown(live, web["users"][user]["uid"], 10001)
        live.chmod(0o2750)
        put(home / "live.py", (TEMPLATES / "live.py").read_text(), 0o644)
        entry = (
            f'from="{addr}",restrict,port-forwarding,permitopen="127.0.0.1:{web["ports"]["db"]}",'
            f'command="/usr/bin/python3 -I {home}/live.py" {key}\n'
        )
        if row.get("toolkit_detached"):
            (home / ".ssh/authorized_keys").unlink(missing_ok=True)
            stop_stream(user, web["users"][user]["uid"])
            put(home / ".ssh/authorized_keys.detached", entry, 0o644)
        elif not (home / ".ssh/authorized_keys.detached").exists():
            put(home / ".ssh/authorized_keys", entry, 0o644)


def install_edge(ctx, info, d):
    web = ctx.state["web"]
    site = web["site"]
    base, state, script, unit, _ = manifest(ctx)
    edge = ctx.source("Portal") / "edge"
    app = ctx.data / "app"
    receiver = dict(d["receiver"])
    for k, value in dict(
        site=site,
        host=web["host"],
        slo=receiver["clients"][ctx.kind],
        oidc=d["client_secret"],
        **{"receiver.json": json.dumps(receiver)},
    ).items():
        put(app / k, value)
    base.mkdir(parents=True, mode=0o700, exist_ok=True)
    web["system"][str(base)] = stamp(base)
    ctx.save()
    put(base / "app-path", str(app))
    put(base / "config", json.dumps(receiver))
    put(base / "id-host", urlsplit(d["issuer"]).hostname)
    put(base / "web-container", container(ctx, SERVICE[ctx.kind]))
    put(base / "site_keys.py", (edge / "site_keys.py").read_text())
    if ctx.kind == "usage":
        put(base / "mysql_tls.py", (edge / "mysql_tls.py").read_text())
    if ctx.kind == "overleaf":
        put(base / "status-path", str(base / "status.inc"))
        put(base / "status.inc", template("status.inc", SITE=site, TOKEN=receiver["clients"][ctx.kind]))
    public = public_key(info["web_pub"])
    authority = hashlib.sha256(public.encode()).hexdigest()
    put(base / "authority", authority)
    text = (edge / "web-trust").read_text()
    require(not TRUST.exists() or digest(TRUST) == digest(edge / "web-trust"), "共享信任工具版本不一致")
    put(TRUST, text, 0o755)
    if not (base / "trust.pem").is_file():
        bundle = output(TRUST, "--initial", input=info["ca"].strip() + "\n")
        put(base / "trust.pem", bundle + "\n", 0o644)
    line = f'restrict,command="{TRUST} {authority}" {public}'
    existing = AUTH.read_text() if AUTH.exists() else ""
    if line not in existing.splitlines():
        require(public not in existing, "该信任公钥已由其他 SSH 命令管理")
        put(AUTH, existing + ("" if not existing or existing.endswith("\n") else "\n") + line + "\n")
    web["authority"] = line
    user = "ce-" + site[-20:]
    user_account(ctx, user)
    cutoff = ctx.data / "restore-revoked.json"
    if ctx.state.get("recovery_pending") and cutoff.exists() and str(state) not in web["system"]:
        uid = web["users"][user]["uid"]
        state.mkdir(mode=0o755)
        state.chmod(0o755)
        os.chown(state, uid, -1)
        put(state / "revoked.json", cutoff.read_text())
        os.chown(state / "revoked.json", uid, -1)
        web["system"][str(state)] = stamp(state)
        ctx.save()
    system_file(ctx, script, (edge / "replica.py").read_text(), 0o644)
    system_file(
        ctx,
        unit,
        template("edge.service", SITE=site, USER=site[-20:]),
        0o644,
    )
    run("systemctl", "daemon-reload")
    run("systemctl", "enable", unit.name)
    run("systemctl", "restart", unit.name)
    web["system"][str(state)] = stamp(state)
    ctx.save()
    wait_for(lambda: (state / "local/status.sock").is_socket() and
             (Path("/run") / unit.stem / "snapshot.sock").is_socket(), 15)


def wait_for(test, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if test():
                return
        except (OSError, http.client.HTTPException, subprocess.CalledProcessError):
            pass
        time.sleep(2)
    raise RuntimeError("等待 Web 组件就绪超时")


def ipv6_available():
    if not socket.has_ipv6:
        return False
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as listener:
            listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            listener.bind(("::", 0))
        return Path("/proc/net/if_inet6").is_file()
    except OSError:
        return False


QUIC_FALLBACK = """# Cube Toolkit UDP listener shared by HTTP/3 sites.
server {
    listen 443 quic reuseport default_server;
    ssl_reject_handshake on;
    return 421;
}
"""


QUIC_DUAL = QUIC_FALLBACK.replace("    ssl_reject", "    listen [::]:443 quic reuseport default_server;\n    ssl_reject")


def reload_nginx(ctx):
    # Own one reuseport listener per address family across all Overleaf sites.
    shared = NGINX / "00-cube-toolkit-quic.conf"
    previous = desired = None
    if ctx.kind == "overleaf":
        if os.path.lexists(shared):
            require(shared.resolve() == shared and shared.is_file(), "共享 QUIC 文件异常")
            previous = shared.read_text()
            require(previous in (QUIC_FALLBACK, QUIC_DUAL), "共享 QUIC 文件不属于 Toolkit")
        for path in NGINX.glob("cube-????????-????-????-????-????????????.conf"):
            if path.is_file() and not path.is_symlink():
                text = path.read_text()
                if "listen [::]:443 quic;" in text:
                    desired = QUIC_DUAL
                    break
                if "listen 443 quic;" in text:
                    desired = QUIC_FALLBACK
    def apply(value):
        if value is None:
            shared.unlink(missing_ok=True)
        else:
            put(shared, value, 0o644)
    if previous != desired:
        apply(desired)
    try:
        run("nginx", "-t")
        run("systemctl", "reload", "nginx")
    except Exception:
        if previous != desired:
            apply(previous)
        raise


def site_config(ctx, values):
    extra = ""
    timeouts = ""
    limit = "32m"
    if ctx.kind == "usage":
        extra = template("usage.inc", **values)
    elif ctx.kind == "overleaf":
        limit = "100m"
        timeouts = "\n        ".join(("proxy_connect_timeout 60s;", "proxy_send_timeout 900s;",
                                      "proxy_read_timeout 900s;", "send_timeout 900s;"))
        quic = alt = ""
        if ctx.config.get("http3"):
            alt = """add_header Alt-Svc 'h3=":443"; ma=86400' always;"""
            quic = "listen 443 quic;\n    http3 on;\n    " + alt
        extra = template("../overleaf/proxy.inc", LOGO=public_files(ctx)[0], QUIC=quic,
                         ALTSVC=alt, TIMEOUTS=timeouts, **values)
    text = template("site.conf", EXTRA=extra, LIMIT=limit, TIMEOUTS=timeouts, **values)

    if ipv6_available():
        text = text.replace("listen 0.0.0.0:443 ssl;", "listen 0.0.0.0:443 ssl;\n    listen [::]:443 ssl;")
        text = text.replace("listen 443 quic;", "listen 443 quic;\n    listen [::]:443 quic;")
    return text


def proxy(ctx, info):
    web = ctx.state["web"]
    site = web["site"]
    tls = ctx.config["tls"]
    ports = web["ports"]
    values = dict(
        IP=web["ip"],
        HOST=web["host"],
        MGMT=info["management_ip"],
        SITE=site,
        CERT=tls["certificate"],
        KEY=tls["private_key"],
        PORT=ports["port"],
        BINDINGS=ports.get("bindings", ports["port"]),
    )
    text = site_config(ctx, values)
    if ctx.kind == "overleaf":
        subnet = output(
            "docker",
            "network",
            "inspect",
            name(ctx) + "_default",
            "--format",
            "{{(index .IPAM.Config 0).Subnet}}",
        )
        text += template(
            "adapter.conf", ADAPTER=ports["adapter"], SUBNET=ipaddress.IPv4Network(subnet), **values
        )
    path = manifest(ctx)[-1]
    previous = path.read_text() if path.exists() else None
    config = output("nginx", "-T", stderr=subprocess.DEVNULL)
    missing = {}
    for addr in ["0.0.0.0", web["ip"]] + (["[::]"] if "listen [::]:443 ssl;" in text else []):
        spec = r"(?:(?:0\.0\.0\.0|\*):)?" if addr == "0.0.0.0" else re.escape(addr) + ":"
        if not re.search(r"(?m)^\s*listen\s+" + spec + r"443\s+ssl\s+[^;]*\bdefault_server\b", config):
            dest = NGINX / ("00-cube-toolkit-" + ("ipv6" if addr == "[::]" else addr) + ".conf")
            require(not dest.exists() and not dest.is_symlink(), "已存在 Nginx 拒绝站点文件")
            missing[dest] = template("reject.conf", ADDRESS=addr)
    if not previous:
        require(
            not re.search(r"(?m)^\s*server_name\s+[^;]*\b" + re.escape(web["host"]) + r"\s*;", config),
            "Nginx 已配置同名站点",
        )
    if ctx.kind == "overleaf":
        system_file(ctx, public_files(ctx)[0], leaf.logo(ctx.data, ctx.root), 0o644)
    system_file(ctx, path, text, 0o600)
    try:
        for dest, content in missing.items():
            put(dest, content, 0o644)
        reload_nginx(ctx)
    except Exception:
        for dest in missing:
            dest.unlink(missing_ok=True)
        if previous:
            system_file(ctx, path, previous, 0o600)
        else:
            path.unlink()
            web["system"].pop(str(path))
            ctx.save()
        raise


def migrate_ai(ctx, previous_images):
    """Bootstrap with the old image's schema on the private network, never publish it."""
    import sqlite3
    source = ctx.data / "sqlite/one-api.db"
    instance = container(ctx, "schema")
    with tempfile.TemporaryDirectory(dir=ctx.runtime) as tmp:
        db_path = Path(tmp) / "source.db"
        with (contextlib.closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src,
              contextlib.closing(sqlite3.connect(db_path)) as dest):
            src.backup(dest)
        override = Path(tmp) / "schema.yaml"
        put(override, yaml.safe_dump({"services": {"ai": {"image": previous_images["ai"]}}}))
        compose(ctx, "-f", "compose.yaml", "-f", override,
                "run", "--rm", "--no-deps", "-d", "--name", instance, "ai")
        try:
            wait_for(lambda: subprocess.run(
                ["docker", "exec", instance, "wget", "-qO", "/dev/null", "http://127.0.0.1:3000/api/status"],
                capture_output=True).returncode == 0, 120)
        finally:
            run("docker", "stop", instance)
        compose(ctx, "run", "--rm", "-T", "--no-deps", "-v", f"{db_path}:/source.db:ro",
                "-v", f"{TEMPLATES}/ai_import.py:/app/ai_import.py:ro",
                "bindings", "python3", "-B", "/app/ai_import.py")


def launch_usage(ctx, *, recreate=False):
    cluster = project(ctx)
    compose(ctx, "up", "-d", "--wait", "db")
    env = {**machine_env(), "ADM_ETC": str(ctx.data / "unified"), "CUBE_INSTANCE_UUID": ctx.instance}
    for cmd in (["bootstrap_db.py"], ["cluster_schema.py"], ["topology.py", "sync"]):
        run("python3", "scripts/" + cmd[0], *cmd[1:], cwd=cluster, env=env)
    if not ctx.state["web"].get("initialized"):
        registration = json.loads((ctx.data / "app/registration.json").read_text())
        run("python3", "-I", manifest(ctx)[0] / "mysql_tls.py", cluster, ctx.instance,
            input=json.dumps(registration.get("mysql_profiles", {})))
    flags = ["--force-recreate"] if recreate else []
    compose(ctx, "up", "-d", "--wait", "--no-build", "--pull", "never", *flags, "web")
    recovery = ctx.data / "app/recovery"
    if not ctx.state["web"].get("initialized"):
        if not recovery.exists():
            put(recovery, "A4!" + secrets.token_hex(24))
        password = recovery.read_text()
        for cmd in ("init", "reset-password"):
            compose(
                ctx,
                "exec",
                "-T",
                "web",
                "python",
                "-m",
                "adm_accounting.manage",
                cmd,
                input=(password + "\n") * 2,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        ctx.state["web"]["initialized"] = True
        ctx.save()


def launch_leaf(ctx, info):
    compose(ctx, "up", "-d", "mongo", "redis")
    script = """
        const fs = require("fs");
        const admin = db.getSiblingDB("admin");
        const auth = admin.auth("root",fs.readFileSync("/mongo-root","utf8").trim());
        if (auth !== 1 && !auth.ok) quit(1);
        if (!admin.runCommand({getCmdLineOpts:1}).parsed.replication) quit(1);
        if (!db.hello().setName) {
            rs.initiate({_id:"overleaf",members:[{_id:0,host:"mongo:27017"}]});
            quit(1);
        }
        if (!db.hello().isWritablePrimary) quit(1);
        const leaf = db.getSiblingDB("sharelatex");
        if (!leaf.getUser("leaf")) leaf.createUser({user:"leaf",pwd:fs.readFileSync("/mongo-app","utf8").trim(),
            roles:[{role:"dbOwner",db:"sharelatex"},{role:"clusterMonitor",db:"admin"}]});
        quit(0);
    """
    web = ctx.state["web"]
    if web.get("native_mongo"):
        script = """
            if (!db.hello().setName) {
                if (IMPORTING) quit(1);
                rs.initiate({_id:"overleaf",members:[{_id:0,host:"mongo:27017"}]});
                quit(1);
            }
            if (db.hello().setName !== "overleaf" || !db.hello().isWritablePrimary) quit(1);
            if (IMPORTING && !db.getSiblingDB("sharelatex").users.findOne()) quit(1);
        """.replace("IMPORTING", "true" if web.get("importing") else "false")
    wait_for(
        lambda: (
            compose(
                ctx, "exec", "-T", "mongo", "mongosh", "--quiet", "--eval", script, capture_output=True
            ).returncode
            == 0
        ),
        180,
    )
    if web.get("importing"):
        # Use the image's ownership verifier in a disposable container. Never
        # persist adoption permission in Compose or the long-running web process.
        compose(ctx, "run", "--rm", "-T", "--no-deps", "--entrypoint", "node",
                "-e", "CUBE_ADOPT_INSTANCE_UUID=" + ctx.instance, "sharelatex",
                "/overleaf/services/web/modules/server-ce-scripts/scripts/check-mongodb.mjs")
    proxy(ctx, info)
    compose(ctx, "up", "-d", "--no-build", "--pull", "never", "sharelatex", "git-bridge")


def app_ready(ctx):
    web = ctx.state["web"]
    path = {"ai": "/api/status", "usage": "/", "overleaf": "/status"}[ctx.kind]
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", web["ports"]["port"], timeout=5)) as conn:
        conn.request("GET", path, headers={"Host": web["host"]})
        return conn.getresponse().status == 200


def healthy(ctx, d):
    if not app_ready(ctx):
        return False
    web = ctx.state["web"]
    if ctx.kind != "usage":
        with contextlib.closing(
            http.client.HTTPConnection("127.0.0.1", web["ports"]["bindings"], timeout=5)
        ) as conn:
            conn.request(
                "POST",
                "/internal/cube-bindings",
                json.dumps(dict(op="probe", instance=ctx.instance, client=web["site"])),
                {"Authorization": "Bearer " + d["binding_token"], "Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            if resp.status != 200 or json.loads(resp.read())["instance"] != ctx.instance:
                return False
    return (manifest(ctx)[1] / "local/status.sock").is_socket()


def remember(ctx, previous_images=None):
    web = ctx.state["web"]
    config = json.loads(compose_output(ctx, "config", "--format", "json"))
    require(config["name"] == name(ctx))
    web["mounts"] = {}
    for key, service_cfg in config["services"].items():
        require(service_cfg["container_name"] == container(ctx, key), "容器名称与实例不符")
        if previous_images and key in ("db", "mongo", "redis") and not (
            ctx.kind == "ai" and key == "db" and key not in previous_images and web.get("import_sqlite")
        ):
            # An older database engine may no longer understand the upgraded files.
            image_id = output("docker", "image", "inspect", service_cfg["image"], "--format", "{{.Id}}")
            require(image_id == previous_images[key], "数据库引擎版本变化，请单独安排数据库迁移")
        web["mounts"][key] = {}
        for m in service_cfg.get("volumes", []):
            require(m["type"] == "bind")
            web["mounts"][key][m["target"]] = [m["source"], not m.get("read_only", False)]
    web["files"] = {str(p): digest(p) for p in files(ctx)}
    keys = {
        "usage": [
            "unified/secrets/" + k for k in ("instance-key", "portal", "report", "monitor", "csrf", "root")
        ],
        "ai": ["app/" + k for k in ("instance_key", "session", "crypto", "mysql-root", "mysql-user",
                                    "mysql-dsn", "mysql-binding")],
        "overleaf": [
            "app/" + k
            for k in (
                "instance_key",
                "mongo-key",
                "mongo-root",
                "mongo-app",
                "redis-pass",
                "invite",
                "session",
            )
        ],
    }[ctx.kind]
    if web.get("native_mongo"):
        keys = [k for k in keys if not k.startswith("app/mongo-")]
    web["data_keys"] = {str(ctx.data / key): digest(ctx.data / key) for key in keys}
    ctx.save()


def deployed(ctx):
    """Read existing credentials without claiming a new registration during upgrades."""
    app = ctx.data / "app"
    info = json.loads((app / "registration.json").read_bytes())
    d = json.loads((app / "access.json").read_bytes())
    validate(ctx, info, d)
    require(info.get("confirmed") and not info.get("removed"), "请先完成实例接入")
    require(d["client_id"] == ctx.state["web"]["site"])
    require(not ctx.config.get("token"), "已有实例升级不能同时更换接入令牌")
    if ctx.kind == "usage":
        require(ctx.state["web"].get("initialized"), "Usage 初始化记录缺失")
        require((project(ctx) / "applications.json").is_file(), "Usage 采集来源清单缺失")
    return info, d


def service_images(ctx, *, running=True):
    """Require every expected service, including Git Bridge, to use its local image."""
    services = json.loads(compose_output(ctx, "config", "--format", "json"))[
        "services"
    ]
    require(services.keys() == ctx.state["web"]["mounts"].keys(), "服务清单不符")
    ids = compose_output(ctx, "ps", "--all", "-q").split()
    require(len(ids) == len(services), "Web 容器不完整")
    images = {}
    for row in json.loads(output("docker", "inspect", *ids)):
        labels = row["Config"]["Labels"]
        key = labels["com.docker.compose.service"]
        require(owned(ctx, labels) and key in services and key not in images)
        if running:
            require(row["State"]["Running"], "服务未运行 " + key)
        ref = services[key]["image"]
        image_id = output("docker", "image", "inspect", ref, "--format", "{{.Id}}")
        require(image_id == row["Image"], "容器镜像不符 " + key)
        images[key] = image_id
    require(images.keys() == services.keys(), "镜像清单不完整")
    return images


def live_scripts(ctx):
    for user, record in ctx.state["web"].get("users", {}).items():
        if "home" in record:
            script = Path("/home") / user / "live.py"
            if script.is_file():
                yield script


def deployment_files(ctx):
    """Only configuration and generated code. Never snapshot database or receiver state here."""
    base, _, script, unit, site = manifest(ctx)
    paths = {script, unit, site, *files(ctx), *public_files(ctx)}
    paths.update(base / k for k in (
        "config", "app-path", "id-host", "web-container", "site_keys.py", "mysql_tls.py",
        "status-path", "status.inc", "authority",
    ))
    paths.update(ctx.data / "app" / k for k in (
        "site", "host", "slo", "oidc", "receiver.json", "binding", "instance_uuid",
        "config.yaml", "variables.env", "redis.conf", "bindings", "summary",
    ))
    if ctx.kind == "usage":
        paths.update(live_scripts(ctx))
        paths.update(ctx.data / "unified/secrets" / k for k in ("oidc", "iam-summary", "iam-bindings"))
        for p in project(ctx).rglob("*"):
            require(not p.is_symlink(), "Usage 部署目录含链接")
            if p.is_file() and "__pycache__" not in p.parts:
                paths.add(p)
    snapshot = {}
    for p in paths:
        require(p.resolve() == p)
        if p.exists():
            st = p.stat()
            require(p.is_file() and st.st_nlink == 1, "部署文件类型异常 " + str(p))
            snapshot[p] = (p.read_bytes(), st.st_mode & 0o777, st.st_uid, st.st_gid)
    return snapshot


def restore_deployment(ctx, snapshot, images, d):
    web = ctx.state["web"]
    for path, expected in web["dirs"].items():
        require(stamp(Path(path)) == expected, "实例目录已替换")
    for p, (data, mode, uid, gid) in snapshot.items():
        require(p.resolve() == p)
        if not p.exists() or p.read_bytes() != data:
            with tempfile.NamedTemporaryFile(dir=p.parent, delete=False) as f:
                f.write(data)
                os.fchown(f.fileno(), uid, gid)
                os.fchmod(f.fileno(), mode)
            Path(f.name).replace(p)
        if str(p) in web["system"]:
            web["system"][str(p)] = stamp(p)
    ctx.save()
    verify(ctx)
    run("systemctl", "daemon-reload")
    unit = manifest(ctx)[3].name
    run("systemctl", "restart", unit)
    reload_nginx(ctx)
    # Reopen file bind mounts even if the restored image reference did not change.
    compose(ctx, "up", "-d", "--no-build", "--pull", "never", "--force-recreate")
    wait_for(lambda: healthy(ctx, d), 240)
    run("systemctl", "is-active", unit)
    verify(ctx)
    require(service_images(ctx) == images, "回退镜像与升级前不符")
    if ctx.state["status"] == "stopped":
        lifecycle(ctx, "stop")


def nest_existing(ctx, moved):
    """Move a stopped pre-nesting instance on the same filesystem."""
    web = ctx.state["web"]
    folder = leaf.root(ctx)
    require(ctx.state["status"] == "stopped", "首次切换内层 Toolkit 请先 bin/backup、bin/stop")
    require(not os.path.lexists(folder), "拒绝接管已有内层目录")
    require(not output("docker", "ps", "-q", "--filter", "label=com.docker.compose.project=" + name(ctx)))
    compose(ctx, "down")
    storage = folder / "data"
    storage.mkdir(parents=True)
    for path in (folder, storage):
        web["dirs"][str(path)] = stamp(path)
    for k in leaf.DIRS:
        src = ctx.data / ("git" if k == "git-bridge" else k)
        dst = storage / k
        require(stamp(src) == web["dirs"][str(src)])
        src.rename(dst)
        moved.append((src, dst))
        web["dirs"][str(dst)] = web["dirs"].pop(str(src))
    web["legacy_rdb"] = True


def update(ctx, previous):
    info, d = deployed(ctx)
    verify(ctx)
    sqlite_upgrade = ctx.kind == "ai" and str(ctx.data / "sqlite") in ctx.state["web"]["dirs"] and (
        str(ctx.data / "mysql") not in ctx.state["web"]["dirs"])
    if sqlite_upgrade:
        require(ctx.state["status"] == "stopped", "SQLite 切换 MySQL 前先执行 bin/backup 和 bin/stop")
        require(not any(os.path.lexists(ctx.data / k) for k in ("mysql", "ai")), "目标目录已存在")
        source = ctx.data / "sqlite/one-api.db"
        require(source.is_file() and source.resolve() == source and source.stat().st_nlink == 1,
                "SQLite 数据文件不存在或路径异常")
    migrating = ctx.kind == "overleaf" and not leaf.active(ctx)
    if migrating:
        require(ctx.state["status"] == "stopped", "首次切换内层 Toolkit 请先 bin/backup、bin/stop")
        require(not os.path.lexists(leaf.root(ctx)), "拒绝接管已有内层目录")
    images = service_images(ctx, running=ctx.state["status"] == "running")
    snapshot = deployment_files(ctx)
    if leaf.active(ctx):
        prior = project(ctx) / "leaf-applied.env"
        if prior.exists() and ctx.state.get("applied"):
            require(digest(prior) == ctx.state["applied"]["files"]["variables.env"],
                    "上次生效的内层配置副本不符")
            env = leaf.root(ctx) / "config/variables.env"
            snapshot[env] = snapshot[prior] = (prior.read_bytes(), 0o600, 0, 0)
    old = copy.deepcopy(ctx.state)
    # A previous standalone prepare may already have staged different images.
    release = old["release"]
    old["web_images"] = {key: release[key] for key in old["web_images"]}
    try:
        prepare(ctx)
    except Exception:
        ctx.state.update(old)
        ctx.save()
        raise
    moved = []
    try:
        if sqlite_upgrade:
            ctx.state["web"]["import_sqlite"] = True
            ctx.save()
        if migrating:
            nest_existing(ctx, moved)
        up(ctx, existing=(info, d), previous_images=images)
        service_images(ctx)
    except Exception as failure:
        if sqlite_upgrade and str(ctx.data / "mysql") in ctx.state["web"]["dirs"]:
            # A partially loaded schema must never be reused or silently deleted.
            compose(ctx, "down", "--timeout", "60")
            hold = ctx.runtime / ("failed-ai-" + secrets.token_hex(6))
            hold.mkdir(mode=0o700)
            for k in ("mysql", "ai"):
                path = ctx.data / k
                if str(path) in ctx.state["web"]["dirs"]:
                    require(stamp(path) == ctx.state["web"]["dirs"][str(path)])
                    path.rename(hold / k)
            print("已保留迁移现场", hold)
        if not migrating and leaf.active(ctx):
            env = leaf.root(ctx) / "config/variables.env"
            if env in snapshot and env.read_bytes() != snapshot[env][0]:
                put(ctx.runtime / "failed-variables.env", env.read_text())
        if migrating and leaf.root(ctx).exists():
            if leaf.active(ctx) and (leaf.root(ctx) / "config/docker-compose.override.yml").exists():
                compose(ctx, "down", "--timeout", "60")
            for src, dst in reversed(moved):
                dst.rename(src)
            leaf.root(ctx).rename(ctx.runtime / ("failed-leaf-" + secrets.token_hex(6)))
        for resource in public_files(ctx):
            if resource not in snapshot and str(resource) in ctx.state["web"]["system"]:
                require(stamp(resource) == ctx.state["web"]["system"][str(resource)])
                resource.unlink()
        ctx.state.update(old)
        ctx.images = release
        try:
            restore_deployment(ctx, snapshot, images, d)
        except Exception as recovery:
            ctx.state["web_recovery_required"] = True
            ctx.save()
            raise RuntimeError("Web 升级失败，自动恢复未通过核验。请核对冷备份和数据库兼容性") from recovery
        raise RuntimeError("Web 升级失败，已恢复并核验原配置和镜像。数据库写入未回退") from failure
    if migrating:
        (project(ctx) / "compose.yaml").unlink(missing_ok=True)
        (project(ctx) / "variables.env").unlink(missing_ok=True)
    ctx.state.pop("web_recovery_required", None)
    if ctx.kind == "usage":
        print("Usage 升级保留原采集范围。若门户来源有变化，请再次执行 bin/up 同步")


def same_sources(ctx, nodes):
    if ctx.state["web"].get("sources_pending"):
        return False
    rows = json.loads((project(ctx) / "applications.json").read_text())
    active = {r["id"]: r for r in rows if not (r.get("retired") or r.get("toolkit_paused"))}
    for node in nodes:
        alias = node["id"]
        require(re.fullmatch("c[1-9][0-9]{0,2}", alias))
        local = active.pop(alias, {})
        if any(local.get(k) != node[k] for k in ("instance", "host", "title", "usageGid")):
            return False
        if local.get("toolkit_resume") or bool(local.get("toolkit_detached")) != bool(node.get("paused")):
            return False
        directory = ctx.data / alias
        for key, expected in (
            ("secrets/collector", node["collector"]),
            ("stream.pub", public_key(node["stream_pub"])),
        ):
            path = directory / key
            require(path.resolve() == path)
            if not path.is_file() or path.read_text().strip() != expected:
                return False
    return not active


def unchanged(ctx):
    info, _ = deployed(ctx)
    if ctx.state.get("recovery_pending"):
        current = host_identity.verified()
        require(current == ctx.state["recovery_host"], "恢复后 SSH 主机密钥再次变化")
        result = api(ctx, "identity", receipt=info["receipt"], host_key=current)
        require(result.get("instance") == ctx.instance, "门户未确认原 Web 实例")
        sources = api(ctx, "sources", receipt=info["receipt"]) if ctx.kind == "usage" else {}
        prepare(ctx)
        # A normal up re-renders all absolute paths and recreates Usage stream users.
        up(ctx, sources=sources if "nodes" in sources else None)
        service_images(ctx)
        (ctx.data / "restore-revoked.json").unlink(missing_ok=True)
        ctx.state["release"] = ctx.images
        ctx.state.pop("recovery_pending")
        ctx.state.pop("recovery_host")
        ctx.save()
        return
    ctx.images = dict(ctx.state["release"])
    if ctx.kind == "usage":
        ctx.state["web_images"] = {"usage": ctx.images["usage"]}
        result = api(ctx, "sources", receipt=info["receipt"])
        if "nodes" in result and not same_sources(ctx, result["nodes"]):
            up(ctx, sources=result)
            service_images(ctx)
            return
    # Compose start is idempotent, including when only one service was stopped externally.
    lifecycle(ctx, "start")
    service_images(ctx)


def up(ctx, *, existing=None, previous_images=None, sources=None):
    if ctx.action == "rollback":
        verify(ctx)
        restored = {}
        for key, current in ctx.state["web_images"].items():
            ref = ctx.images.get(key, current)
            prefix = prefix_for(ctx) + "-" + key + ":"
            legacy = name(ctx) + "-" + key + ":"
            if ref.startswith(legacy):
                prefix = legacy
            if ref.startswith(prefix):
                identifier = ref.removeprefix(prefix)
                require(
                    re.fullmatch(TOKEN, identifier)
                    and output("docker", "image", "inspect", ref, "--format", "{{.Id}}")
                    == "sha256:" + identifier,
                    "回滚镜像缺失或标签已更换",
                )
                restored[key] = ref
            else:
                restored[key] = image(ctx, key)
        ctx.state["web_images"] = restored
    if ctx.kind == "ai" and ctx.state.get("web", {}).get("import_sqlite"):
        require(previous_images and "db" not in previous_images, "SQLite 迁移中断，请核对冷备份并恢复")
    info, d = existing or claim(ctx)
    stage = "preflight"
    try:
        require(not info.get("removed"), "恢复需重新下载原实例配置")
        web = allocate(ctx, d)
        stage = "render"
        ticket = None
        if sources is not None:
            ticket = sources["ticket"]
            info["nodes"] = sources["nodes"]
            web["sources_pending"] = True
            ctx.save()
        install_edge(ctx, info, d)
        if ctx.kind == "usage":
            render_usage(ctx, info, d)
            if existing:
                for script in live_scripts(ctx):
                    put(script, (TEMPLATES / "live.py").read_text(), 0o644)
            else:
                streams(ctx)
        else:
            render_app(ctx, info, d)
        remember(ctx, previous_images)
        stage = "launch"
        if ctx.kind == "usage":
            launch_usage(ctx, recreate=bool(existing))
        else:
            if ctx.kind == "overleaf":
                launch_leaf(ctx, info)
            else:
                compose(ctx, "up", "-d", "--wait", "--pull", "never", "db")
                if web.get("import_sqlite"):
                    migrate_ai(ctx, previous_images)
                    web.pop("import_sqlite")
                    web["skip_image_rollback"] = True
                flags = ["--force-recreate"] if existing else []
                compose(ctx, "up", "-d", "--pull", "never", "--no-deps", *flags, "ai")
            wait_for(lambda: app_ready(ctx), 240 if ctx.kind == "overleaf" else 90)
            compose(ctx, "up", "-d", "--pull", "never", "bindings")
        stage = "health"
        wait_for(lambda: healthy(ctx, d), 240 if ctx.kind == "overleaf" else 90)
        web.pop("importing", None)
        if ctx.kind != "overleaf":
            proxy(ctx, info)
        # Compose reconciles the existing project without changing its network.
        verify(ctx)
        inspect_docker(ctx, dict(web, typed_names=True))
        web["typed_names"] = True
        run("systemctl", "is-active", manifest(ctx)[3].name)
        ctx.images = {**ctx.images, **ctx.state["web_images"]}
        if ticket:
            api(ctx, "sources-applied", receipt=info["receipt"], ticket=ticket)
            web.pop("sources_pending", None)
        if leaf.active(ctx):
            put(project(ctx) / "leaf-applied.env", (leaf.root(ctx) / "config/variables.env").read_text())
        if not info.get("confirmed"):
            stage = "receipt"
            args = dict(
                receipt=info["receipt"],
                host=web["ip"],
                port=int(ctx.config.get("ssh_port", 22)),
                host_key=host_key(),
            )
            if ctx.kind == "usage":
                args["db_port"] = web["ports"]["db"]
            api(ctx, "healthy", **args)
            info["confirmed"] = True
            info.pop("nodes", None)
            put(ctx.data / "app/registration.json", json.dumps(info))
    except Exception:
        if not info.get("confirmed"):
            with contextlib.suppress(Exception):
                api(ctx, "failed", receipt=info["receipt"], detail=stage)
        raise


def signal_stream(username, uid):
    # Container users may have the same numeric UID. Never signal by UID.
    found = False
    for path in Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):
            if path.stat().st_uid != uid or not (path / "ns/pid").samefile("/proc/self/ns/pid"):
                continue
            fd = os.pidfd_open(int(path.name))
            try:
                command = (
                    (path / "cmdline").read_bytes().replace(b"\x00", b" ").strip().decode(errors="replace")
                )
                if path.stat().st_uid == uid and (
                    command.startswith((f"sshd: {username}@", f"sshd-session: {username}@"))
                    or command == f"/usr/bin/python3 -I /home/{username}/live.py"
                ):
                    signal.pidfd_send_signal(fd, signal.SIGTERM)
                    found = True
            finally:
                os.close(fd)
    return found


def stop_stream(username, uid, *, remove=None):
    # The SSH key is already withdrawn, but a login admitted just before that
    # change may still be starting. Re-scan on E_USER_BUSY until logind and
    # sshd have released the account. Never force deletion or kill other jobs.
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        account = pwd.getpwnam(username)
        home = Path("/home") / username
        require(account.pw_uid == uid and account.pw_dir == str(home), "采集账号归属已变化")
        if remove is not None:
            require(
                account.pw_gecos == remove["instance"] and stamp(home) == remove["home"],
                "采集账号或目录已替换",
            )
        if not signal_stream(username, uid):
            if remove is None:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                run("userdel", username, capture_output=True, timeout=remaining)
                return
            except subprocess.CalledProcessError as exc:
                if exc.returncode != 8:
                    raise
            except subprocess.TimeoutExpired:
                break
        time.sleep(max(0, min(0.5, deadline - time.monotonic())))
    raise RuntimeError(f"采集账号 {username} 仍被占用，保留现场，请检查进程后重试")


def uninstall(ctx, info):
    web = ctx.state["web"]
    base, state, script, unit, site_conf = manifest(ctx)
    if not web.get("removing"):
        api(ctx, "check-remove", receipt=info["receipt"])
        web["removing"] = True
        ctx.save()
    if str(site_conf) in web["system"]:
        site_conf.unlink()
        del web["system"][str(site_conf)]
        ctx.save()
    reload_nginx(ctx)
    if str(unit) in web["system"]:
        run("systemctl", "disable", "--now", unit.name)
    compose(ctx, "down", "--timeout", "60")
    for username, record in list(web["users"].items()):
        if "home" in record:
            home = Path("/home") / username
            uid = record["uid"]
            for entry in ("authorized_keys", "authorized_keys.detached"):
                (home / ".ssh" / entry).unlink(missing_ok=True)
            stop_stream(username, uid, remove={"instance": ctx.instance, "home": record["home"]})
            require(stamp(home) == record["home"])
            shutil.rmtree(home)
        else:
            run("userdel", username)
        del web["users"][username]
        ctx.save()
    for path in (script, unit, state, base, *public_files(ctx)):
        if str(path) not in web["system"]:
            continue
        require(stamp(path) == web["system"][str(path)])
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
        del web["system"][str(path)]
        ctx.save()
    run("systemctl", "daemon-reload")
    line = web["authority"]
    authority = hashlib.sha256(public_key(info["web_pub"]).encode()).hexdigest()
    if AUTH.exists() and not any(p.read_text().strip() == authority for p in EDGE.glob("*/authority")):
        content = AUTH.read_text()
        put(AUTH, "".join(v for v in content.splitlines(keepends=True) if v.rstrip("\n") != line))
    api(ctx, "removed", receipt=info["receipt"])
    info["removed"] = True
    put(ctx.data / "app/registration.json", json.dumps(info))
    web.pop("removing")
    ctx.save()


def lifecycle(ctx, action):
    verify(ctx)
    info = json.loads((ctx.data / "app/registration.json").read_bytes())
    d = json.loads((ctx.data / "app/access.json").read_bytes())
    validate(ctx, info, d)
    require(d["client_id"] == ctx.state["web"]["site"])
    unit = manifest(ctx)[3].name
    if action == "remove":
        uninstall(ctx, info)
    elif action == "status":
        compose(ctx, "ps", "--all")
        print(
            unit,
            subprocess.run(
                ["systemctl", "is-active", unit], check=False, capture_output=True, text=True
            ).stdout.strip(),
        )
    elif action == "logs":
        if leaf.active(ctx):
            compose(ctx, "logs", "-n", "100", "web", "clsi")
        else:
            compose(ctx, "logs", "--tail", "100")
        run("journalctl", "-u", unit, "-n", "50", "--no-pager")
    elif action in ("stop", "restart", "start"):
        require(not ctx.state["web"].get("removing"), "请先完成移除")
        if action != "start":
            if leaf.active(ctx):
                # Drain clients before Compose stops MongoDB and Redis.
                compose(ctx, "stop", "--timeout", "60", "sharelatex", "git-bridge", "bindings")
            compose(ctx, "stop", "--timeout", "60")
            run("systemctl", "stop", unit)
        if action != "stop":
            run("systemctl", "start", unit)
            compose(ctx, "start")
            wait_for(lambda: healthy(ctx, d), 240)
            verify(ctx)
    else:
        raise ValueError("不支持的 Web 命令")
    return True


def backup_paths(ctx):
    if leaf.active(ctx):
        require(hashlib.sha256(leaf.logo(ctx.data, ctx.root)).hexdigest() ==
                ctx.state["applied"]["files"].get("logo.png"), "Logo 尚未生效，请先执行 bin/up")
        require(digest(leaf.root(ctx) / "config/variables.env") == ctx.state["applied"]["files"]["variables.env"],
                "内层配置尚未生效，请先执行 bin/up")
    verify(ctx)
    base, state, *_ = manifest(ctx)
    require(not ctx.state["web"].get("sources_pending"), "请先完成采集来源同步")
    require(not (base / "mysql-rollback.json").exists(), "请先完成 MySQL 证书轮换")
    require((base / "trust.pem").is_file(), "缺少 Web 信任链")
    require(not output("docker", "ps", "-q", "--filter", "label=com.docker.compose.project=" + name(ctx)),
            "容器仍在运行，请先执行 bin/stop")
    require(output("systemctl", "show", "-p", "ActiveState", "--value", manifest(ctx)[3].name) == "inactive",
            "边缘服务尚未停机")
    deployed(ctx)
    return [base / "trust.pem", state / "revoked.json"]


def backup_metadata(ctx):
    return dict(host_key=host_identity.verified())


def restore_check(ctx, old_root, system):
    check_config(ctx)
    ctx.recovery_host = host_identity.confirm(ctx.restore_metadata["host_key"])
    data = ctx.restore_data
    app = data / "app"
    info = json.loads((app / "registration.json").read_bytes())
    access = json.loads((app / "access.json").read_bytes())
    validate(ctx, info, access)
    web = ctx.state["web"]
    require(info.get("confirmed") and not info.get("removed") and not ctx.config.get("token"))
    require(web["site"] == access["client_id"] and web["host"] == access["CUBE_INTERNAL_HOST"])
    require(not web.get("removing") and not web.get("sources_pending"))
    if ctx.kind == "usage":
        require(web.get("initialized") and (data / "cluster/applications.json").is_file())
    for key in ("files", "data_keys", "dirs"):
        for path, expected in web[key].items():
            relative = Path(path).relative_to(old_root / "data")
            require(".." not in relative.parts)
            staged = data / relative
            if key == "dirs":
                require(staged.is_dir() and staged.resolve() == staged)
            else:
                require(digest(staged) == expected, "Web 配置或凭据不符 " + str(relative))
    for path in (*manifest(ctx), *public_files(ctx)):
        require(path.resolve() == path and not path.exists(), "Web 系统路径已有内容 " + str(path))
    for user, record in web["users"].items():
        require(re.fullmatch(r"(?:ce-[a-f0-9]{20}|cu[a-f0-9]{16}c[1-9][0-9]{0,2})", user))
        try:
            pwd.getpwnam(user)
        except KeyError:
            pass
        else:
            raise ValueError("Web 服务用户已存在 " + user)
        if "home" in record:
            home = Path("/home") / user
            require(not home.exists() and home.resolve() == home, "采集用户目录已存在")
    base, state, *_ = manifest(ctx)
    trust = system / base.relative_to("/") / "trust.pem"
    ssl.create_default_context(cafile=str(trust))
    cutoff = system / state.relative_to("/") / "revoked.json"
    if cutoff.exists():
        require(isinstance(json.loads(cutoff.read_bytes()), dict))
    if shutil.which("docker") and Path("/run/docker.sock").exists():
        inspect_docker(ctx, {})


def restore(ctx, old_root, system):
    # Account IDs, directory inodes and Compose bind sources are local to the new machine.
    web = ctx.state["web"]
    dirs = [str(ctx.data / Path(p).relative_to(old_root / "data")) for p in web["dirs"]]
    keys = {str(ctx.data / Path(p).relative_to(old_root / "data")): h for p, h in web["data_keys"].items()}
    web.update(users={}, system={}, hashes={}, files={}, mounts={}, data_keys=keys,
               dirs={path: stamp(Path(path)) for path in dirs})
    base, state, *_ = manifest(ctx)
    base.mkdir(parents=True, mode=0o700)
    put(base / "trust.pem", (system / base.relative_to("/") / "trust.pem").read_text(), 0o644)
    web["system"][str(base)] = stamp(base)
    cutoff = system / state.relative_to("/") / "revoked.json"
    if cutoff.exists():
        put(ctx.data / "restore-revoked.json", cutoff.read_text())
    ctx.state.pop("previous", None)
    ctx.state["recovery_pending"] = True
    ctx.state["recovery_host"] = ctx.recovery_host
