"""Local, single-owner management installation. Use the components' own renderers."""

import hashlib
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import UUID, uuid4

import yaml

from container_logs import logging_config
import db_images

LAB = Path("/root/lab")
NGINX = Path("/etc/nginx/conf.d")
TEMPLATES = Path(__file__).resolve().parents[1] / "templates/management"
PROJECTS = {"auth": ["postgresql", "server", "worker"], "ldap": ["ldap"]}
RADIUS = Path("/etc/cube-bmc")
SYSTEMD = Path("/etc/systemd/system")
PG_CONF = Path("/etc/postgresql")
# postgres must never need traversal rights on /root or on the Toolkit directory.
PG_MOUNT = Path("/var/lib/cubeportalpg")
PG_MOUNT_UNIT = "var-lib-cubeportalpg.mount"
LABEL = "org.cube.instance"
PORT = "15432"
CA = Path("/usr/local/share/ca-certificates/cube.crt")
UNITS = [
    "cube-directory.socket",
    "cube-links.socket",
    "cube-links-cleanup.timer",
    "cube-cert.socket",
    "cube-cert.timer",
    "cube-policy.service",
    "cube-check.service",
    "cube-slo.service",
    "cube-delivery.service",
    "cube-push.socket",
    "cube-push.service",
    "cube-roles.timer",
    "cube-enroll.timer",
    "cube-addresses.timer",
]
SITES = ["00-events.conf", "00-cube-web.conf", "cube.conf", "internal.conf"]


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def run(*args, cwd=None, env=None, data=None):
    # Blueprint responses, LDAP tokens and environment dumps must never reach logs.
    p = subprocess.run(
        args,
        check=False,
        input=data,
        capture_output=True,
        text=True,
        cwd=cwd,
        env={
            **{
                k: v
                for k, v in os.environ.items()
                if not k.startswith(
                    ("COMPOSE_", "PG", "AUTHENTIK_", "DOCKER_", "CUBE_PORTAL_DSN")
                )
            },
            **(env or {}),
        },
    )
    if p.returncode:
        message = str(args[0])
        if message in ("python3", "bash"):
            message += " " + Path(args[1]).name
        elif message in ("docker", "systemctl"):
            message += " " + args[1]
            if message == "systemctl is-active":
                message += " " + args[2]
        lines = re.findall(r"^CUBE_LINE=(\d+)$", p.stderr, re.MULTILINE)
        if lines:
            message += " 行 " + lines[-1]
        raise RuntimeError(f"管理端执行失败 {message} (exit {p.returncode})")
    return p.stdout.strip()


def write(path, content, mode=0o600):
    require(not path.is_symlink(), f"拒绝替换链接 {path}")
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        f.write(content)
        os.fchmod(f.fileno(), mode)
    Path(f.name).replace(path)


def site_env(cfg):
    site = cfg["site"]
    suffix = site["host_suffix"]
    domain = suffix + "." + site["internal_domain"]
    return {
        "M": str(ipaddress.IPv4Address(site["management_ip"])),
        "IN": site["internal_domain"],
        "OUT": site["external_domain"],
        "SUFFIX": suffix,
        "LAN": str(ipaddress.IPv4Network(cfg["portal"]["enrollment_network"])),
        "MGMT": "management" + domain,
        "ID": "id" + domain,
        "PORTAL": "portal" + domain,
        "BASE": str(LAB),
    }


def admin_email(ctx):
    env = LAB / "auth/.env"
    if ctx.state.get("core_ids") and env.is_file():
        for line in env.read_text().splitlines():
            if line.startswith("AUTHENTIK_BOOTSTRAP_EMAIL="):
                return line.partition("=")[2]
    initial = getattr(ctx, "initial", ctx.config.get("bootstrap", {}))
    return initial.get("admin_email", ctx.config["portal"].get("admin_email", "admin@example.org"))


def configs(ctx):
    cfg = ctx.config
    site = cfg["site"]
    ids = ctx.state.get("core_ids", {})
    for component in ("SSO", "Portal", "Compute", "BMC"):
        if component == "BMC" and not cfg["bmc"]["enabled"]:
            continue
        source = ctx.source(component)
        c = yaml.safe_load((source / "config.example.yaml").read_text())
        if component == "BMC":
            addr = site["management_ip"]
            c.update(
                server=addr,
                listen=addr,
                authentik="https://" + addr,
                port=cfg["bmc"]["port"],
                listen_port=cfg["bmc"]["port"],
            )
        else:
            c["site"] = {k: site[k] for k in c["site"]}
            if component == "SSO":
                c["instances"]["sso"] = ids.get("sso", "")
                c["authentik"]["postgres_image"] = db_images.image(ctx, "postgres")
            elif component == "Portal":
                c["instances"].update(
                    management=ctx.instance, portal=ids.get("portal", "")
                )
                c["footer_text"] = cfg.get("footer_text", "")
                c["portal"].update(cfg["portal"], admin_email=admin_email(ctx), dsn=f"dbname=cube_portal port={PORT} host=/var/lib/cube-portal-socket")
                c["smtp"] = cfg["smtp"]
                c["cloudflare"].update(cfg.get("cloudflare", {}))
            else:
                c["ssh"]["recovery_user"] = cfg["portal"]["recovery_user"]
        yield component, source, c


def render(ctx, dest=None):
    with tempfile.TemporaryDirectory() as tmp:
        for name, source, cfg in configs(ctx):
            path = Path(tmp) / (name + ".yaml")
            write(path, yaml.safe_dump(cfg))
            if name == "BMC":
                run("python3", source / "install.py", "--config", path, "--check")
                if dest:
                    write(dest / "bmc.yaml", path.read_text())
                continue
            out = dest / ("cube-" + name.lower()) if dest else None
            if out and out.exists():
                continue
            run(
                "python3",
                source / "configure.py",
                "--config",
                path,
                *(["--output", out] if out else ["--check"]),
            )


def check_environment(ctx):
    cfg = ctx.config
    for key, fields in {
        "site": "management_ip internal_domain external_domain transport host_suffix",
        "tls": "certificate private_key",
        "portal": "enrollment_network recovery_user" + (" admin_email" if "admin_email" in cfg.get("portal", {}) else ""),
        "bmc": "enabled port",
        "smtp": "mode host port sender user password_file",
    }.items():
        require(
            isinstance(cfg.get(key), dict) and set(cfg[key]) == set(fields.split()),
            "请核对 " + key,
        )
    require(type(cfg["bmc"]["enabled"]) is bool, "请核对 bmc.enabled")
    smtp = cfg["smtp"]
    if smtp["mode"] == "sink":
        require(
            smtp["port"] == 10259 and not smtp["password_file"],
            "sink 仅允许本地 10259 且不带密码",
        )
    site = site_env(cfg)
    no_proxy = ",".join(
        [
            os.environ.get("NO_PROXY", os.environ.get("no_proxy", "")),
            "localhost",
            "127.0.0.1",
            site["M"],
            site["MGMT"],
            site["ID"],
            site["PORTAL"],
        ]
    )
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = no_proxy
    run("getent", "-s", "files", "passwd", cfg["portal"]["recovery_user"])
    cert, key = (Path(cfg["tls"][k]) for k in ("certificate", "private_key"))
    require(
        all(p.is_absolute() and p.is_file() for p in (cert, key)), "请核对 tls 路径"
    )
    require(
        run("openssl", "x509", "-in", cert, "-pubkey", "-noout")
        == run("openssl", "pkey", "-in", key, "-pubout", "-passin", "pass:"),
        "TLS 密钥不匹配",
    )
    for host in ("ID", "PORTAL", "MGMT"):
        if host == "MGMT" and cfg["site"]["transport"] == "ip":
            continue
        require(
            set(socket.gethostbyname_ex(site[host])[2]) == {site["M"]},
            "管理地址解析不一致 " + host,
        )
        if host != "MGMT":
            run(
                "openssl",
                "verify",
                "-untrusted",
                cert,
                "-verify_hostname",
                site[host],
                cert,
            )
    if cfg.get("client_cache") and "render" not in ctx.state.get(
        "management_steps", []
    ):
        cache = Path(cfg["client_cache"])
        require(cache.is_absolute() and cache.is_dir(), "client_cache 须为已有绝对目录")
        run(
            "python3",
            ctx.source("Compute") / "join/install.py",
            "--prepare-clients",
            cache,
            "--offline",
        )


def check(ctx):
    check_environment(ctx)
    if not ctx.state.get("management_ready"):
        if getattr(ctx, "initial", {}).get("crypto") is not None:
            run("python3", ctx.source("SSO") / "bootstrap/crypto_profiles.py",
                data=json.dumps(ctx.initial["crypto"]))
        render(ctx)
    if ctx.state.get("management_ready"):
        from management_update import validate
        validate(ctx)
    if "core_ids" in ctx.state:
        verify(ctx)
    else:
        empty_host(ctx)


def empty_host(ctx, *, restoring=False):
    # Fixed names are part of SSO/Portal's operational interface.
    paths = [
        LAB,
        CA,
        RADIUS,
        PG_MOUNT,
        SYSTEMD / PG_MOUNT_UNIT,
        NGINX / "public.conf",
        Path("/etc/sssd/sssd.conf"),
        Path("/etc/sudoers.d/cube-full"),
        Path("/etc/ssh/sshd_config.d/60-cube.conf"),
        Path("/var/lib/misc/passwd.db"),
        Path("/var/lib/misc/group.db"),
        Path(f"/run/postgresql/.s.PGSQL.{PORT}"),
    ]
    if not restoring:
        paths.extend([ctx.data / "lab", ctx.data / "portal-pg"])
    paths.extend(NGINX / name for name in SITES)
    for folder in (
        "/etc",
        "/etc/pam.d",
        "/usr/local/lib",
        "/usr/local/share",
        "/usr/local/sbin",
        "/etc/systemd/system",
        "/etc/nginx",
        "/var/lib",
    ):
        paths.extend(Path(folder).glob("cube-*"))
    paths.extend(Path("/etc/postgresql").glob("*/cube"))
    for path in paths:
        require(not path.exists() and not path.is_symlink(), f"管理资源已存在 {path}")
    for user in ("cube-policy", "cube-check", "cube-roles"):
        require(
            not any(
                row.startswith(user + ":")
                for row in Path("/etc/passwd").read_text().splitlines()
            ),
            f"系统账号冲突 {user}",
        )
    ip = site_env(ctx.config)["M"]
    ports = [(ip, 443), (ip, 636), ("127.0.0.1", 9000)]
    if ctx.config["smtp"]["mode"] == "sink":
        ports.append(("127.0.0.1", 10259))
    for addr in ports:
        with socket.socket() as sock:
            sock.bind(addr)
    if ctx.config["bmc"]["enabled"]:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind((ip, ctx.config["bmc"]["port"]))
    if (
        shutil.which("docker")
        and subprocess.run(
            ["systemctl", "is-active", "--quiet", "docker"], check=False
        ).returncode
        == 0
    ):
        verify_projects(ctx, fresh=True)


def prepare(ctx, *, restoring=False):
    if not restoring and "core_ids" in ctx.state:
        return
    packages = [
        "docker.io",
        "docker-cli",
        "docker-compose",
        "nginx",
        "python3-cryptography",
        "python3-requests",
        "python3-yaml",
        "ldap-utils",
        "curl",
        "git",
        "ca-certificates",
        "openssl",
        "postgresql-client",
        "python3-psycopg",
        "python3-venv",
        "python3-jwt",
        "python3-pil",
        "python3-bcrypt",
        "libnss-db",
        "libnss-systemd",
        "openssh-client",
        "procps",
        "iproute2",
        "libpam-sss",
        "libnss-sss",
        "sssd-ldap",
        "sssd-tools",
        "openssh-server",
        "sudo",
    ]
    if ctx.config["smtp"]["mode"] == "sink":
        packages.append("python3-aiosmtpd")
    missing = [
        p
        for p in packages
        if subprocess.run(
            ["dpkg", "-s", p], check=False, capture_output=True
        ).returncode
    ]
    if missing:
        env = {"DEBIAN_FRONTEND": "noninteractive"}
        old = os.umask(0o022)
        try:
            run("apt-get", "update", env=env)
            run(
                "apt-get", "install", "-y", "--no-install-recommends", *missing, env=env
            )
        finally:
            os.umask(old)
    run("systemctl", "enable", "--now", "docker", "nginx", "ssh")
    run("docker", "compose", "version")
    empty_host(ctx, restoring=restoring)


def projects(ctx):
    if ctx.state.get("pg_container") or "core_ids" not in ctx.state:
        yield "cube-portal-pg", LAB / "cube-portal-pg"
    yield "auth", LAB / "auth"
    yield "ldap", LAB / "ldap"
    if ctx.config["bmc"]["enabled"]:
        yield "cube-bmc-radius", RADIUS


def compose(name, folder, *args):
    return run("docker", "compose", "-p", name, *args, cwd=folder)


def radius_name():
    outpost = json.loads(Path("/etc/cube-policy/bmc.json").read_text())["outpost"]
    return f"cube-bmc-{UUID(outpost)}-radius"


def sso_name(ctx, service):
    if service == "portal-pg":
        return f"cube-portal-{UUID(ctx.state['core_ids']['portal'])}-postgresql"
    return f"cube-sso-{UUID(ctx.state['core_ids']['sso'])}-{service}"


def verify_projects(ctx, fresh=False):
    radius = None
    if not fresh and ctx.config["bmc"]["enabled"] and (
        ctx.state.get("management_ready") or Path("/etc/cube-policy/bmc.json").exists()
    ):
        radius = radius_name()
    for project, folder in projects(ctx):
        label = "com.docker.compose.project=" + project
        names = run(
            "docker", "ps", "-a", "--filter", "label=" + label, "--format", "{{.Names}}"
        ).splitlines()
        expected = {}
        if not fresh:
            if project == "cube-portal-pg":
                expected = {sso_name(ctx, "portal-pg"): "portal-pg"}
            elif project in PROJECTS:
                expected = {sso_name(ctx, s): s for s in PROJECTS[project]}
            elif radius:
                expected = {radius: "radius"}
        if (
            ctx.state.get("management_ready")
            and ctx.state.get("status") != "removed"
            and not fresh
        ):
            require(set(names) == set(expected), "管理容器缺失 " + project)
        if fresh:
            # Component UUIDs only exist after setup. Reserve the Compose projects first.
            require(not names, "容器项目冲突 " + project)
        elif expected:
            all_names = run("docker", "ps", "-a", "--format", "{{.Names}}").splitlines()
            require(
                not set(expected).intersection(set(all_names) - set(names)),
                "容器名被其他项目占用 " + project,
            )
        require(set(names) <= set(expected), "发现未登记的容器 " + project)
        if project in PROJECTS:
            network = project + "_default"
            networks = run(
                "docker", "network", "ls", "--format", "{{.Name}}"
            ).splitlines()
            if network in networks:
                net = json.loads(run("docker", "network", "inspect", network))[0]
                require(
                    not fresh and (net.get("Labels") or {}).get(LABEL) == ctx.instance,
                    "网络归属冲突 " + network,
                )
                allowed = set(expected)
                if project == "ldap" and radius:
                    allowed.add(radius)
                require(
                    all(
                        endpoint["Name"] in allowed
                        for endpoint in (net.get("Containers") or {}).values()
                    ),
                    "网络有其他容器 " + network,
                )
        for name in names:
            info = json.loads(run("docker", "inspect", name))[0]
            labels = info["Config"]["Labels"]
            require(
                Path(labels["com.docker.compose.project.working_dir"]).resolve()
                == folder.resolve(),
                "Compose 工作目录不匹配 " + name,
            )
            if project == "cube-portal-pg":
                require(labels.get(LABEL) == ctx.instance and info["HostConfig"]["NetworkMode"] == "none",
                        "Portal PostgreSQL 容器归属或网络不符")
            if project in PROJECTS:
                require(labels.get(LABEL) == ctx.instance, "容器归属冲突 " + name)
            service = labels["com.docker.compose.service"]
            require(
                expected[name] == service,
                "容器服务名不符",
            )
            mounts = expected_mounts(ctx, service)
            actual = {
                m["Destination"]: str(Path(m["Source"]).resolve())
                for m in info["Mounts"]
            }
            require(
                mounts == actual and all(m["Type"] == "bind" for m in info["Mounts"]),
                "实际挂载不符 " + name,
            )


def expected_mounts(ctx, service):
    base = ctx.data / "lab"
    if service in ("ldap", "radius"):
        return {"/cube.crt": str(base / "ca.crt")}
    if service == "postgresql":
        mount = "/var/lib/postgresql" if ctx.state.get("pg_container") else "/var/lib/postgresql/data"
        return {mount: str(base / "auth/database")}
    if service == "portal-pg":
        return {"/var/lib/postgresql": str(ctx.data / "portal-pg/db"),
                "/var/run/postgresql": "/var/lib/cube-portal-socket",
                "/etc/passwd": str(base / "cube-portal-pg/passwd")}
    require(service in ("server", "worker"), "未登记的管理服务")
    volumes = {
        "/data": "data",
        "/blueprints/cube": "blueprints",
        "/templates": "custom-templates",
    }
    if service == "worker":
        volumes["/certs"] = "certs"
    return {dest: str(base / "auth" / src) for dest, src in volumes.items()}


def stamp(path):
    info = path.stat()
    return [info.st_dev, info.st_ino]


def config_id(ctx, config=None):
    # The download cache is only needed when the package is built.
    cfg = {k: v for k, v in (config or ctx.config).items() if k not in ("client_cache", "build")}
    return hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()


def verify(ctx):
    if ctx.state.get("recovery_pending"):
        import host_identity
        require(ctx.state["host_key"] == host_identity.verified(),
                "管理机 SSH 主机密钥已变化，请检查恢复目标")
    base = ctx.data / "lab"
    require(
        ctx.state.get("management_config", config_id(ctx)) in {config_id(ctx), config_id(ctx, getattr(ctx, "previous_config", None))},
        "管理配置与安装记录不符，请先核对站点与实例",
    )
    for path, original in ctx.state.get("management_dirs", {}).items():
        directory = Path(path)
        require(
            directory.resolve() == directory and stamp(directory) == original,
            "管理数据目录已替换",
        )
    for path, original in ctx.state.get("compose_hashes", {}).items():
        require(digest(Path(path)) == original, "Compose 文件已更改，请核对挂载和归属")
    require(
        LAB.is_symlink()
        and LAB.readlink() == base
        and base.resolve() == base
        and (base / ".instance").read_text().strip() == ctx.instance,
        "管理目录归属不符",
    )
    for path in (
        base / "auth",
        base / "auth/database",
        base / "ldap",
        ctx.data / "portal-pg",
    ):
        require(path.resolve() == path and not path.is_mount(), "管理数据目录发生变更")
    require(ctx.state["core_ids"]["management"] == ctx.instance, "管理 UUID 不符")
    if ctx.state.get("pg_container"):
        if ctx.state.get("pg_version"):
            import management_pg
            management_pg.check(ctx)
    elif ctx.state.get("pg_version"):
        verify_pg_mount(ctx)
        require(
            (ctx.data / "portal-pg/db/PG_VERSION").read_text().strip()
            == ctx.state["pg_version"],
            "Portal 数据库主版本不符",
        )
        pg = run(
            "pg_conftool", ctx.state["pg_version"], "cube", "show", "data_directory"
        )
        require(
            pg.split("=", 1)[1].strip(" '") == str(PG_MOUNT / "db"),
            "Portal 数据库目录不符",
        )
    verify_projects(ctx)


def mark(ctx, key):
    ctx.state.setdefault("management_steps", []).append(key)
    ctx.save()


def step(ctx, key, func):
    if key not in ctx.state.get("management_steps", []):
        print("管理端安装", key, flush=True)
        func()
        mark(ctx, key)


def setup(ctx):
    base = ctx.data / "lab"
    if "core_ids" not in ctx.state:
        base.mkdir(mode=0o700)
        write(base / ".instance", ctx.instance)
        LAB.symlink_to(base)
        ctx.state["management_config"] = config_id(ctx)
        ctx.state["pg_container"] = True
        ctx.state["core_ids"] = {
            "management": ctx.instance,
            "sso": str(uuid4()),
            "portal": str(uuid4()),
        }
        ctx.save()
    for name in ("guard", "ldap", "auth", "clients"):
        (LAB / name).mkdir(mode=0o700, exist_ok=True)
    site = site_env(ctx.config)
    write(
        LAB / "site", "".join(f"export {k}={shlex.quote(v)}\n" for k, v in site.items())
    )
    for name, key in (("web.crt", "certificate"), ("web.key", "private_key")):
        if not (LAB / name).is_symlink():
            (LAB / name).symlink_to(ctx.config["tls"][key])
        require(
            str((LAB / name).readlink()) == ctx.config["tls"][key],
            "TLS 路径与安装记录不符",
        )
    render(ctx, LAB)
    installer = LAB / "cube-compute/join/install.py"
    cache = ctx.config.get("client_cache")
    if cache:
        for arch in ("amd64", "arm64"):
            name = "cloudflared-linux-" + arch
            shutil.copyfile(Path(cache) / name, LAB / "clients" / name)
    run(
        "python3",
        installer,
        "--prepare-clients",
        LAB / "clients",
        *(["--offline"] if cache else []),
    )


def configure_compose(ctx, name):
    cfg = yaml.safe_load((LAB / "cube-sso" / (name + ".yml")).read_text())
    labels = {LABEL: ctx.instance}
    cfg["networks"] = {"default": {"labels": labels}}
    for service, svc in cfg["services"].items():
        svc.setdefault("environment", {})["TZ"] = "Asia/Shanghai"
        svc["container_name"] = sso_name(ctx, service)
        svc["labels"] = labels
        svc["logging"] = logging_config()
    if name == "auth":
        del cfg["volumes"]
        db = cfg["services"]["postgresql"]
        db["command"] = ["postgres", "-c", "timezone=Asia/Shanghai", "-c", "log_timezone=Asia/Shanghai"]
        db["volumes"] = ["./database:/var/lib/postgresql"]
        # During initdb the temporary server accepts socket clients before
        # creation of POSTGRES_DB. Only the final server listens on loopback.
        db["healthcheck"] = {
            "test": ["CMD-SHELL", 'pg_isready -h 127.0.0.1 -d "$${POSTGRES_DB}" -U "$${POSTGRES_USER}"'],
            "interval": "5s", "timeout": "5s", "retries": 36,
        }
        db.setdefault("environment", {})["PGDATA"] = "/var/lib/postgresql/18/docker"
        env = LAB / "auth/.env"
        if not env.exists():
            values = (LAB / "cube-sso/.env").read_text()
            values += (
                "AUTHENTIK_BOOTSTRAP_EMAIL="
                + admin_email(ctx)
                + "\n"
            )
            for k in (
                "PG_PASS",
                "AUTHENTIK_SECRET_KEY",
                "AUTHENTIK_BOOTSTRAP_PASSWORD",
                "AUTHENTIK_BOOTSTRAP_TOKEN",
            ):
                initial = getattr(ctx, "initial", {})
                value = initial.get("admin_password") if k == "AUTHENTIK_BOOTSTRAP_PASSWORD" else None
                values += k + "=" + (value or secrets.token_hex(32)) + "\n"
            write(env, values)
        for d in ("blueprints", "custom-templates", "data", "certs"):
            directory = LAB / "auth" / d
            directory.mkdir(mode=0o700, exist_ok=True)
            if d != "certs":
                os.chown(directory, 1000, 1000)
    write(LAB / name / "compose.yaml", yaml.safe_dump(cfg, sort_keys=False))


def template(name, env):
    text = (TEMPLATES / (name + ".template")).read_text()
    for key, value in env.items():
        text = text.replace("@" + key + "@", value)
    require(not re.search(r"@[A-Z]+@", text), "站点模板有未填写字段")
    return text


def reload_nginx():
    run("nginx", "-t")
    run("systemctl", "reload", "nginx")


def sso(ctx):
    configure_compose(ctx, "auth")
    for src, target in [
        ("web.inc", NGINX.parent / "cube-web.inc"),
        ("web-default.conf", NGINX / "00-cube-web.conf"),
    ]:
        write(target, (LAB / "cube-sso/bootstrap" / src).read_text(), 0o644)
    shutil.copyfile(TEMPLATES / "id.template", LAB / "id.template")
    write(NGINX / "cube.conf", template("id", site_env(ctx.config)), 0o644)
    reload_nginx()
    compose("auth", LAB / "auth", "up", "-d")
    bootstrap(ctx, "cube-sso/wait_ready.py")
    run("python3", LAB / "cube-sso/bootstrap/instance.py", "--init", cwd=LAB / "auth")
    bootstrap(ctx, "cube-sso/bootstrap/pki.py", "signing")
    bootstrap(ctx, "cube-sso/bootstrap/brand.py")
    bootstrap(ctx, "cube-sso/bootstrap/pki.py", "init")
    (LAB / "ca.crt").chmod(0o644)
    run("install", "-m644", LAB / "ca.crt", CA)
    run("update-ca-certificates")


def bootstrap(ctx, script, *args):
    env = site_env(ctx.config)
    if script.endswith("/pki.py"):
        env["CUBE_INITIAL_CRYPTO"] = json.dumps(ctx.initial.get("crypto", {}))
    for line in (LAB / "auth/.env").read_text().splitlines():
        key, value = line.split("=", 1)
        env[key] = shlex.split(value)[0]
    run("python3", LAB / script, *args, env=env, cwd=LAB)


def ldap_net():
    subnet = run(
        "docker",
        "network",
        "inspect",
        "ldap_default",
        "--format",
        "{{(index .IPAM.Config 0).Subnet}}",
    )
    return str(ipaddress.IPv4Network(subnet))


def ldap(ctx):
    configure_compose(ctx, "ldap")
    run("install", "-m600", LAB / "ldap.env", LAB / "ldap/ldap.env")
    compose("ldap", LAB / "ldap", "create")
    env = dict(site_env(ctx.config), LDAP=ldap_net())
    write(NGINX / "internal.conf", template("directory", env), 0o644)
    path = NGINX / "cube.conf"
    write(path, path.read_text().replace(" ssl default_server;", " ssl;"), 0o644)
    reload_nginx()
    compose("ldap", LAB / "ldap", "up", "-d")
    for i in range(60):
        try:
            answer = run(
                "timeout",
                "5",
                "ldapsearch",
                "-LLL",
                "-x",
                "-H",
                "ldaps://" + env["ID"] + ":636",
                "-D",
                "cn=CUBE_LDAP_READER,ou=users,dc=cube,dc=test",
                "-y",
                LAB / "reader.secret",
                "-b",
                "dc=cube,dc=test",
                "(cn=akadmin)",
                "cn",
            )
            if "cn: akadmin" in answer.lower():
                return
        except RuntimeError:
            pass
        time.sleep(2)
    raise RuntimeError("LDAPS 查询未通过")


def native_units(ctx):
    return [] if ctx.state.get("pg_container") else [pg_unit(ctx)]


def pg_unit(ctx):
    return "postgresql@" + ctx.state["pg_version"] + "-cube.service"


def pg_files(ctx, version):
    source = str(ctx.data / "portal-pg")
    require(re.fullmatch(r"[0-9]+", version) and source.startswith("/") and
            not re.search(r"[\\\x00-\x1f]", source), "PostgreSQL 路径或版本无效")
    return {
        SYSTEMD / PG_MOUNT_UNIT: (
            "[Unit]\nDescription=Cube Portal database bind mount\n"
            "[Mount]\nWhat=" + source.replace("%", "%%") +
            "\nWhere=" + str(PG_MOUNT) + "\nType=none\nOptions=bind\n"
        ),
        SYSTEMD / ("postgresql@" + version + "-cube.service.d/cube.conf"): (
            "[Unit]\nBindsTo=" + PG_MOUNT_UNIT + "\nAfter=" + PG_MOUNT_UNIT + "\n"
        ),
    }


def verify_pg_mount(ctx):
    source = ctx.data / "portal-pg"
    require(source.resolve() == source and PG_MOUNT.resolve() == PG_MOUNT and
            source.samefile(PG_MOUNT) and not (source / "db").is_symlink(),
            "Portal 数据库挂载归属不符")
    for path, content in pg_files(ctx, ctx.state["pg_version"]).items():
        require(path.resolve() == path and path.read_text() == content,
                "Portal 数据库挂载配置不符")


def database(ctx):
    import management_pg as pg
    pg.config(ctx)
    pg.start(ctx)
    ctx.state["pg_version"] = pg.MAJOR
    ctx.save()
    pg.create_roles()
    cmd = pg.sql()
    if not run(
        *cmd, "-c", "SELECT 1 FROM pg_database WHERE datname='cube_portal'", cwd="/"
    ):
        run(*cmd, "-c", "CREATE DATABASE cube_portal", cwd="/")
    run(
        *cmd,
        "-c",
        'REVOKE ALL ON DATABASE cube_portal FROM PUBLIC; GRANT CONNECT ON DATABASE cube_portal TO "cube-policy","root","cube-check","cube-roles"',
        cwd="/",
    )
    cmd.append("cube_portal")
    for schema in ("schema", "portal", "replica", "mail", "enroll", "instances"):
        if schema == "schema" and run(
            *cmd, "-c", "SELECT to_regclass('public.revisions')", cwd="/"
        ):
            continue
        run(
            *cmd,
            *(["-1"] if schema == "schema" else []),
            "-f",
            "-",
            cwd="/",
            data=(LAB / "cube-portal/database" / (schema + ".sql")).read_text(),
        )
    identity(ctx, init=True)
    from management_update import migrate
    migrate(ctx)
    # Only first install can seed the policy. No later up or retry can reset it.
    policy = run("python3", LAB / "cube-sso/bootstrap/crypto_profiles.py",
                 data=json.dumps(ctx.initial.get("crypto", {})))
    require(re.fullmatch(r'[a-zA-Z0-9{}":, _.-]+', policy), "签发策略格式无效")
    run(*cmd, "-f", "-", cwd="/", data="INSERT INTO crypto_policy(id,settings) VALUES(1,'"
        + policy + "'::jsonb) ON CONFLICT DO NOTHING;")


def identity(ctx, init=False):
    ids = json.loads(
        run(
            "python3",
            LAB / "cube-portal/database/identity.py",
            *(["--init"] if init else []),
        )
    )
    require(ids == ctx.state["core_ids"], "管理实例、数据库和安装密钥不匹配")


def auth_bridge():
    networks = json.loads(run("docker", "network", "inspect", "auth_default",
                              "--format", "{{json .IPAM.Config}}"))
    for entry in networks:
        subnet = ipaddress.ip_network(entry["Subnet"])
        if subnet.version == 4 and entry.get("Gateway"):
            gateway = ipaddress.ip_address(entry["Gateway"])
            require(gateway in subnet and subnet.prefixlen >= 8, "认证容器网关异常")
            return str(gateway), str(subnet)
    raise RuntimeError("隔离收件箱需要认证容器 IPv4 网关")


def install_inbox(ctx, undo=None, *, restored=False):
    if ctx.config["smtp"]["mode"] != "sink":
        return
    gateway, subnet = auth_bridge()
    script = Path("/usr/local/lib/cube-inbox.py")
    unit = SYSTEMD / "cube-inbox.service"
    if restored:
        # Offline restore uses the archived script and unit, even when Docker
        # chooses a different subnet on the replacement host.
        content = re.sub(r"(?m)^Environment=CUBE_INBOX_BRIDGE=.*$",
                         f"Environment=CUBE_INBOX_BRIDGE={gateway}", unit.read_text())
        content = re.sub(r"(?m)^IPAddressAllow=[0-9./]+$", f"IPAddressAllow={subnet}", content)
        write(unit, content, 0o644)
        run("systemctl", "daemon-reload")
        return
    src = ctx.source("Portal") / "lab"
    if undo:
        undo.keep(script)
        undo.keep(unit)
    write(script, (src / "inbox.py").read_text(), 0o644)
    # Keep the receiver off the LAN, including after a blank-host restore.
    content = (src / unit.name).read_text()
    content = content.replace("[Unit]", "[Unit]\nAfter=docker.service")
    content = content.replace("[Service]", f"[Service]\nEnvironment=CUBE_INBOX_BRIDGE={gateway}\nIPAddressAllow={subnet}")
    write(unit, content, 0o644)
    run("systemctl", "daemon-reload")


def password_recovery(ctx):
    args = [auth_bridge()[0]] if ctx.config["smtp"]["mode"] == "sink" else []
    run("python3", LAB / "cube-sso/bootstrap/recovery.py", LAB / "guard/smtp", *args)


def portal(ctx):
    if ctx.config["smtp"]["mode"] == "sink":
        install_inbox(ctx)
        run("systemctl", "enable", "--now", "cube-inbox.service")
    shutil.copyfile(TEMPLATES / "internal.template", LAB / "internal.template")
    write(
        LAB / "guard/internal.conf",
        template("internal", dict(site_env(ctx.config), LDAP=ldap_net())),
    )
    run("bash", TEMPLATES / "portal.sh", cwd=LAB)


def join_package(ctx):
    dest = Path("/usr/local/share/cube-join")
    run("install", "-d", "-m755", dest)
    with tempfile.TemporaryDirectory(dir=LAB) as tmp:
        folder = Path(tmp)
        (folder / "collector").mkdir()
        shutil.copytree(LAB / "cube-compute", folder / "cube-compute")
        import release
        refs = release.pins(ctx.root)
        installer = folder / "cube-compute/join/install.py"
        with installer.open("a") as f:
            f.write("\n# toolkit-versions: " + json.dumps(
                {key: refs[key] for key in ("Compute", "Portal")}, sort_keys=True
            ) + "\n")
        shutil.copytree(LAB / "cube-portal/bindings", folder / "bindings")
        shutil.copyfile(
            LAB / "cube-portal/policy/nodeproof.py", folder / "nodeproof.py"
        )
        shutil.copyfile(LAB / "ca.crt", folder / "cube.crt")
        for arch in ("amd64", "arm64"):
            filename = "cloudflared-linux-" + arch
            shutil.copyfile(LAB / "clients" / filename, folder / filename)
        run(
            "tar",
            "-czf",
            "package.tgz",
            *sorted(p.name for p in folder.iterdir()),
            cwd=folder,
        )
        for name in ("install.py", "package.tgz"):
            src = folder / (
                "cube-compute/join/install.py" if name == "install.py" else name
            )
            run("install", "-m644", src, dest / name)
            run(
                "curl",
                "-fsS",
                "--max-time",
                "90",
                "https://" + site_env(ctx.config)["PORTAL"] + "/join/" + name,
                "-o",
                folder / "readback",
            )
            run("cmp", "-s", src, folder / "readback")


def digest(path):
    if path.is_symlink():
        return "link:" + str(path.readlink())
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ssh_files():
    files = [
        Path("/etc/pam.d") / name
        for name in [
            "common-account",
            "common-session",
            "sshd",
            "sudo",
            "sudo-i",
            "cube-auth",
            "cube-session",
            "cube-account",
            "cube-session-noninteractive",
        ]
    ]
    files.extend(
        Path("/etc") / name
        for name in [
            "sssd/sssd.conf",
            "ssh/sshd_config.d/60-cube.conf",
            "sudoers.d/cube-full",
            "nsswitch.conf",
            "cube-node",
            "cube-telemetry",
        ]
    )
    files.extend(Path("/var/lib/misc") / name for name in ("passwd.db", "group.db"))
    return files


def save_ssh():
    before = LAB / "ssh-before"
    before.mkdir(mode=0o700, exist_ok=True)
    for path in ssh_files():
        if path.exists():
            require(not path.is_symlink(), "SSH 配置为链接，请人工复核")
            run("cp", "-a", path, before / path.name)


def restore_ssh():
    before = LAB / "ssh-before"
    for path in ssh_files():
        original = before / path.name
        if original.exists():
            run("cp", "-a", "--remove-destination", original, path)
        else:
            path.unlink(missing_ok=True)
    run("sshd", "-t")
    run("visudo", "-c")
    run("systemctl", "reload", "ssh")
    run("systemctl", "stop", "sssd")
    # A fresh NSS installation must materialize its own database links.
    active = Path("/var/lib/cube-replica/active")
    if active.is_symlink():
        require(active.resolve().parent == active.parent, "NSS 副本目录异常")
        active.rename(active.with_name("retained-" + str(uuid4())))


def install_ssh(ctx):
    save_ssh()
    try:
        run("bash", LAB / "cube-portal/management/install", cwd=LAB)
    except BaseException:
        restore_ssh()
        raise
    ctx.state["ssh_files"] = {str(p): digest(p) for p in ssh_files()}


def units(ctx):
    return UNITS + (
        ["cube-inbox.service"] if ctx.config["smtp"]["mode"] == "sink" else []
    )


def wait_portal(ctx):
    # An anonymous POST must reach the policy service via nginx's Unix socket.
    # A static index can succeed while the socket is missing or inaccessible.
    origin = "https://" + site_env(ctx.config)["PORTAL"]
    for _ in range(30):
        try:
            code = run(
                "curl",
                "--noproxy",
                "*",
                "--max-time",
                "3",
                "-sS",
                "-o",
                "/dev/null",
                "-w",
                "%{http_code}",
                "-H",
                "Origin: " + origin,
                "-H",
                "Content-Type: application/json",
                "-H",
                "X-Cube-Request: console",
                "-d",
                "{}",
                origin + "/cube-sessions/api/state",
            )
            if code == "401":
                return
        except RuntimeError:
            pass
        time.sleep(1)
    raise RuntimeError("Portal API 未就绪，请核对 Nginx、cube-policy 及套接字权限")


def health(ctx):
    if ctx.state.get("pg_container"):
        import management_pg as pg
        require(run(*pg.sql("-c", "SELECT 1"), cwd="/") == "1", "Portal 数据库未就绪")
    for unit in units(ctx) + ["sssd", "ssh"] + native_units(ctx):
        require(
            run("systemctl", "is-active", unit) == "active", "管理服务未就绪 " + unit
        )
    for host in ("ID", "PORTAL"):
        path = "/-/health/ready/" if host == "ID" else "/"
        run(
            "curl",
            "--noproxy",
            "*",
            "--max-time",
            "10",
            "--retry",
            "6",
            "--retry-all-errors",
            "-fsS",
            "https://" + site_env(ctx.config)[host] + path,
            "-o",
            "/dev/null",
        )
    wait_portal(ctx)
    identity(ctx)
    if ctx.config["bmc"]["enabled"]:
        # No registered device means the listener must be allowed to stay stopped.
        run(
            "python3",
            "-I",
            "-c",
            'import sys; sys.path.insert(0,"/usr/local/lib/cube-bmc"); import runtime; sys.exit(not runtime.ready())',
        )


def up(ctx):
    if ctx.state.get("management_ready"):
        lifecycle(ctx, "start")
        return
    step(ctx, "render", lambda: setup(ctx))
    step(ctx, "sso", lambda: sso(ctx))
    step(ctx, "directory", lambda: bootstrap(ctx, "cube-sso/bootstrap/directory.py"))
    step(ctx, "ldaps", lambda: ldap(ctx))
    step(
        ctx,
        "portal-identity",
        lambda: bootstrap(ctx, "cube-portal/bootstrap/portal.py"),
    )
    step(ctx, "postgres", lambda: database(ctx))
    step(ctx, "portal", lambda: portal(ctx))
    step(ctx, "password-recovery", lambda: password_recovery(ctx))
    step(ctx, "ssh", lambda: install_ssh(ctx))
    step(ctx, "join", lambda: join_package(ctx))
    if ctx.config["bmc"]["enabled"]:
        step(
            ctx,
            "bmc",
            lambda: run(
                "python3",
                ctx.source("BMC") / "install.py",
                "--config",
                LAB / "bmc.yaml",
            ),
        )
    verify(ctx)
    health(ctx)
    unit_names = units(ctx) + [
        "cube-directory@.service",
        "cube-links@.service",
        "cube-links-cleanup.service",
        "cube-cert.service",
        "cube-cert@.service",
        "cube-local-proof.service",
        "cube-roles.service",
        "cube-enroll.service",
        "cube-addresses.service",
    ]
    ctx.state["managed_units"] = {name: digest(SYSTEMD / name) for name in unit_names}
    require(all(ctx.state["managed_units"].values()), "管理服务单元不完整")
    ctx.state["management_ready"] = True
    ctx.state["management_config"] = config_id(ctx)
    ctx.state["management_dirs"] = {
        str(ctx.data / d): stamp(ctx.data / d)
        for d in ("lab", "lab/auth", "lab/auth/database", "lab/ldap", "portal-pg", "portal-pg/db")
    }
    ctx.state["compose_hashes"] = {
        str(folder / "compose.yaml"): digest(folder / "compose.yaml")
        for _, folder in projects(ctx)
    }
    ctx.state["sites"] = {name: digest(NGINX / name) for name in SITES}
    ctx.save()


def stop(ctx):
    if ctx.config["bmc"]["enabled"]:
        if (
            run(
                "docker", "inspect", radius_name(), "--format", "{{.State.Running}}"
            )
            == "true"
        ):
            ctx.state["radius_active"] = True
        elif ctx.state.get("status") == "running":
            ctx.state["radius_active"] = False
        ctx.save()
    run(
        "systemctl",
        "stop",
        *units(ctx),
        "cube-enroll.service",
        "cube-roles.service",
        "cube-cert.service",
        "cube-addresses.service",
        "cube-links-cleanup.service",
        "cube-local-proof.service",
    )
    for name, folder in reversed(list(projects(ctx))):
        compose(name, folder, "stop", "-t", "90")
    if not ctx.state.get("pg_container"):
        run("systemctl", "stop", pg_unit(ctx))


def restore_integrations(ctx):
    """Resume only files we staged in this very restoration attempt."""
    resume = ctx.state.get("restoring", False)
    for path in ssh_files():
        expected = (
            ctx.state["ssh_files"][str(path)]
            if ctx.state.get("ssh_restored")
            else digest(LAB / "ssh-before" / path.name)
        )
        require(digest(path) == expected, "本机 SSH 已变更，请人工核对 " + str(path))
    sources = [
        (LAB / "sites" / name, NGINX / name, ctx.state["sites"][name]) for name in SITES
    ]
    sources += [
        (LAB / "units" / name, SYSTEMD / name, sig)
        for name, sig in ctx.state["managed_units"].items()
    ]
    for source, dest, sig in sources:
        actual = digest(dest)
        allowed = {sig}
        if dest == NGINX / "internal.conf":
            allowed.add(ctx.state.get("restoring_internal"))
        require(
            digest(source) == sig
            and (actual is None or (resume and actual in allowed)),
            "恢复文件变更或系统路径冲突 " + str(dest),
        )
    ctx.state["restoring"] = True
    ctx.save()
    # Docker can allocate a different subnet after down. Never serve the old ACL.
    compose("ldap", LAB / "ldap", "create")
    internal = template("internal", dict(site_env(ctx.config), LDAP=ldap_net()))
    ctx.state["restoring_internal"] = hashlib.sha256(internal.encode()).hexdigest()
    ctx.save()
    for source, dest, _ in sources:
        if dest == NGINX / "internal.conf":
            write(dest, internal, 0o644)
            write(LAB / "guard/internal.conf", internal)
        else:
            run("install", "-m644", source, dest)
    if not ctx.state.get("pg_container"):
        write(PG_CONF / ctx.state["pg_version"] / "cube/start.conf", "auto\n", 0o644)
    run("systemctl", "daemon-reload")
    reload_nginx()


def start(ctx):
    removed = ctx.state.get("status") == "removed"
    if removed:
        restore_integrations(ctx)
    recovering = ctx.state.get("recovery_pending")
    if recovering:
        reload_nginx()
    if ctx.state.get("pg_container"):
        import management_pg as pg
        pg.start(ctx)
    else:
        run("systemctl", "start", pg_unit(ctx))
        actual = run(
            "runuser",
            "-u",
            "postgres",
            "--",
            "psql",
            "-XqAt",
            "-p",
            PORT,
            "-d",
            "cube_portal",
            "-c",
            "show data_directory",
            cwd="/",
        )
        require(actual == str(PG_MOUNT / "db"), "Portal 实际数据库路径与登记不符")
    compose("auth", LAB / "auth", "up", "-d")
    run(
        "python3",
        LAB / "cube-sso/wait_ready.py",
        env={"AUTHENTIK_WEB__BASE_URL": "https://" + site_env(ctx.config)["ID"]},
    )
    if recovering:
        password_recovery(ctx)
    identity(ctx)
    compose("ldap", LAB / "ldap", "up", "-d")
    if ctx.config["bmc"]["enabled"]:
        if ctx.state.get("radius_active"):
            compose(
                "cube-bmc-radius", RADIUS, "up", "-d", "--wait", "--wait-timeout", "90"
            )
        else:
            # Reconcile changed options on upgrade without activating a dormant outpost.
            compose("cube-bmc-radius", RADIUS, "create")
    if removed or recovering:
        run("systemctl", "enable", *units(ctx))
    run("systemctl", "start", *units(ctx))
    if (removed or recovering) and not ctx.state.get("ssh_restored"):
        wait_portal(ctx)
        install_ssh(ctx)
        ctx.state["ssh_restored"] = True
        ctx.save()
    health(ctx)
    if recovering:
        run("systemctl", "daemon-reload")
        ctx.state.pop("recovery_pending")
        ctx.state.pop("ssh_restored", None)
        ctx.save()
    if removed:
        ctx.state["sites"]["internal.conf"] = ctx.state.pop("restoring_internal")
        ctx.state.pop("restoring")
        ctx.state.pop("ssh_restored")


def remove(ctx):
    for name, sig in ctx.state.get("managed_units", {}).items():
        require(
            digest(SYSTEMD / name) == sig,
            "系统单元已更改，拒绝移除 " + name,
        )
    for name in SITES:
        require(
            digest(NGINX / name) == ctx.state["sites"][name],
            "站点已变更，拒绝移除 " + name,
        )
    for path in ssh_files():
        require(
            digest(path) == ctx.state["ssh_files"][str(path)],
            "SSH 配置已变更，拒绝移除 " + str(path),
        )
    stop(ctx)
    restore_ssh()
    run("systemctl", "disable", *units(ctx))
    (LAB / "units").mkdir(mode=0o700, exist_ok=True)
    for name in ctx.state.get("managed_units", {}):
        path = SYSTEMD / name
        shutil.copyfile(path, LAB / "units" / name)
        path.unlink()
    if not ctx.state.get("pg_container"):
        write(PG_CONF / ctx.state["pg_version"] / "cube/start.conf", "manual\n", 0o644)
    run("systemctl", "daemon-reload")
    (LAB / "sites").mkdir(mode=0o700, exist_ok=True)
    for name in SITES:
        shutil.copyfile(NGINX / name, LAB / "sites" / name)
        (NGINX / name).unlink()
    reload_nginx()
    for name, folder in reversed(list(projects(ctx))):
        compose(name, folder, "down")


def lifecycle(ctx, action):
    verify(ctx)
    if action in ("status", "logs"):
        if action == "status":
            subprocess.run(
                [
                    "systemctl",
                    "show",
                    "-p",
                    "Id,ActiveState",
                    *units(ctx),
                    *native_units(ctx),
                ],
                check=True,
            )
            for name, folder in projects(ctx):
                print(
                    compose(
                        name, folder, "ps", "-a", "--format", "{{.Name}} {{.Status}}"
                    )
                )
        else:
            # Select only systemd state transitions. Application logs may contain credentials.
            subprocess.run(
                [
                    "journalctl",
                    "--no-pager",
                    "-n",
                    "60",
                    "_PID=1",
                    *["UNIT=" + u for u in units(ctx) + native_units(ctx)],
                ],
                check=True,
            )
    elif action == "remove":
        remove(ctx)
    elif action in ("start", "stop", "restart"):
        if action != "start":
            stop(ctx)
        if action != "stop":
            start(ctx)
    else:
        raise RuntimeError("不支持的管理端操作")


def assert_databases_stopped(ctx):
    # A reboot or an external service restart can make the saved status stale.
    container = ctx.state.get("pg_container")
    if container:
        if ctx.state["status"] != "removed":
            require(run("docker", "inspect", sso_name(ctx, "portal-pg"), "--format",
                        "{{.State.Running}}") == "false", "Portal PostgreSQL 尚未停止，拒绝冷备份")
    else:
        require(
            run("systemctl", "show", "-p", "ActiveState", "--value", pg_unit(ctx))
            == "inactive",
            "Portal PostgreSQL 尚未停止，拒绝冷备份",
        )
    for path in (ctx.data / "portal-pg/db", ctx.data / "lab/auth/database"):
        if container:
            path = path / "18/docker"
        require(
            not (path / "postmaster.pid").exists(),
            "数据库仍在运行或存在未清理的 PID 文件",
        )
    if ctx.state["status"] != "removed":
        for services in PROJECTS.values():
            for service in services:
                name = sso_name(ctx, service)
                require(run("docker", "inspect", name, "--format", "{{.State.Running}}") == "false",
                        "SSO " + ("PostgreSQL" if service == "postgresql" else service)
                        + " 尚未停止，拒绝冷备份")
        if ctx.config["bmc"]["enabled"]:
            require(run("docker", "inspect", radius_name(), "--format", "{{.State.Running}}") == "false",
                    "RADIUS 尚未停止，拒绝冷备份")
        # Stopping an Accept=yes socket does not terminate existing request units.
        # Do not interrupt a credential rotation or an account transaction.
        writers = [name.replace("@.", "@*.") for name in ctx.state.get("managed_units", {})]
        if writers:
            active = run("systemctl", "list-units", "--no-legend", "--no-pager", "--plain",
                         "--state=active,activating,deactivating,reloading", *writers)
            require(not active, "仍有管理端服务或请求未结束，请待其完成后重新备份")


def backup_paths(ctx):
    """Only include paths belonging to this management installation."""
    require(ctx.state.get("management_ready"), "请先完成管理端安装")
    verify(ctx)
    assert_databases_stopped(ctx)
    from management_recovery import backup_files
    return backup_files(ctx)


def backup_metadata(ctx):
    from management_recovery import metadata
    return metadata(ctx)


def restore_check(ctx, old_root, system):
    from management_recovery import check_restore
    check_restore(ctx, old_root, system, ctx.restore_data)


def restore(ctx, old_root, system):
    from management_recovery import recover
    recover(ctx, old_root, system)


def preflight(ctx, previous):
    import management_update
    management_update.prepare(ctx, previous)


def update(ctx, previous):
    import management_update
    management_update.apply(ctx, previous)


def reconfigure(ctx, previous):
    import management_update
    management_update.reconfigure(ctx, previous)
