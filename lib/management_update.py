"""Existing management installations. Never run initial user, key or schema setup."""
import copy
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

import yaml

from container_logs import logging_config

import management as m
import management_pg as pg
import db_images
from management import LAB, NGINX, RADIUS, SYSTEMD, require, run, write

LOCAL = Path("/usr/local")
LIB = LOCAL / "lib"
SSHD_PAM = Path("/etc/pam.d/sshd")
SSSD = Path("/etc/sssd/sssd.conf")
JOIN = LOCAL / "share/cube-join"


def validate(ctx):
    old, new = ctx.previous_config, ctx.config
    for key in ("site", "bmc", "cloudflare"):
        require(old.get(key) == new.get(key), f"{key} 变化涉及站点或外部登记，需要专项迁移")
    for key in ("recovery_user", "admin_email"):
        require(old["portal"].get(key) == new["portal"].get(key), f"{key} 只用于首装")
    require(old["smtp"]["mode"] == new["smtp"]["mode"], "更换收件服务类型需单独迁移")
    require(not ctx.state.get("maintenance_failed"), "上次更新未能自动恢复，请先核对冷备份")
    for key in ("token_file", "client_secret_file"):
        path = new.get("cloudflare", {}).get(key)
        if path and ctx.state.get("applied"):
            require(m.digest(Path(path)) == ctx.state["applied"]["files"].get("cloudflare." + key),
                    "Cloudflare 凭据需专项轮换")
    if ctx.state.get("status") == "removed":
        require(m.config_id(ctx) == ctx.state["management_config"], "请先使用原配置恢复实例")


def patches(root):
    for p in sorted((root / "migrations/portal").glob("*.sql")):
        require(re.fullmatch(r"[0-9]{4}_[a-z0-9_]+\.sql", p.name), "迁移文件名无效")
        text = p.read_text()
        require(not re.search(r"(?im)^\s*(?:\\|(?:BEGIN|END|COMMIT|ROLLBACK)\s*;)", text),
                "迁移脚本须由 Toolkit 管理事务")
        yield p.name, hashlib.sha256(text.encode()).hexdigest(), text


def migrate(ctx):
    """Append-only, backwards-compatible changes under one PostgreSQL transaction."""
    runner = Path(__file__).with_name("migrate.py").read_text()
    try:
        run("runuser", "-u", "postgres", "--", "python3", "-I", "-c", runner, m.PORT, str(pg.SOCKET),
            data=json.dumps(list(patches(ctx.root))), cwd="/")
    except RuntimeError as exc:
        raise RuntimeError("Portal 数据库迁移事务失败，请核对版本、迁移历史和数据库日志") from exc


def prepare(ctx, previous):
    validate(ctx)
    for group in ("sites", "managed_units"):
        base = NGINX if group == "sites" else SYSTEMD
        for name, expected in ctx.state[group].items():
            require(m.digest(base / name) == expected, "受管文件已被修改 " + name)
    pg.prepare(ctx)
    list(patches(ctx.root))
    ctx.stage = tempfile.TemporaryDirectory(dir=ctx.runtime)
    root = Path(ctx.stage.name)
    m.render(ctx, root)
    ctx.config_only = local_config_only(ctx, previous)
    ctx.auth_changes = False
    for project, folder in m.projects(ctx):
        old = yaml.safe_load((folder / "compose.yaml").read_text())["services"]
        if project == pg.PROJECT:
            new = {"portal-pg": {"image": db_images.image(ctx, "postgres")}}
        elif project == "cube-bmc-radius":
            new = {"radius": yaml.safe_load((root / "bmc.yaml").read_text())}
        else:
            new = yaml.safe_load((root / "cube-sso" / (project + ".yml")).read_text())["services"]
        require(old.keys() == new.keys(), "服务集合变化，需要专项迁移")
        for role, svc in new.items():
            ref = svc["image"]
            current = old[role]["image"]
            if ref == current:
                continue
            require(re.fullmatch(r"[\w./:-]+@sha256:[0-9a-f]{64}", ref), "管理镜像须锁定摘要")
            if role in ("postgresql", "portal-pg") and ctx.state.get("pg_container"):
                require(current.split(":")[1].split(".")[0] == pg.MAJOR == ref.split(":")[1].split(".")[0],
                        "PostgreSQL 跨大版本需单独迁移")
            if role == "server":
                ctx.auth_changes = True
            run("docker", "pull", ref)


def linked_files(root):
    portal = root / "cube-portal"
    sso = root / "cube-sso"
    for src, dest in (
        ("policy/*.py", LIB/"cube-policy"), ("policy/*.js", LOCAL/"share/cube-sessions"),
        ("policy/*.css", LOCAL/"share/cube-sessions"), ("policy/index.html", LOCAL/"share/cube-sessions"),
        ("policy/applications.json", LIB/"cube-policy"), ("bindings/bridge.py", LIB/"cube-links"),
        ("edge/refresh.py", LIB/"cube-addresses"), ("management/node_addresses.py", LIB/"cube-addresses"),
    ):
        for path in portal.glob(src):
            yield path, dest / path.name
    for src, dest in {
        "management/ssh/connections.py": LIB/"cube-node/connections.py",
        "bindings/node.py": LOCAL/"sbin/cube-links-node", "push/relay.py": LIB/"cube-relay.py",
        "enforce/posix.py": LIB/"cube-roles.py", "enforce/status.py": LIB/"cube-check.py",
        "push/hub.py": LIB/"cube-hub.py", "edge/replica.py": LIB/"cube-edge.py",
        "domains.env": Path("/etc/cube-policy/domains.env"),
        "policy/jwks.nginx": NGINX.parent/"cube-jwks.inc",
        "push/events.conf": NGINX/"00-events.conf",
        "credentials/smtp": LAB/"guard/smtp",
    }.items():
        yield portal/src, dest
    yield sso/"slo/server.py", LIB/"cube-slo.py"
    yield sso/"bootstrap/web.inc", NGINX.parent/"cube-web.inc"
    yield sso/"bootstrap/web-default.conf", NGINX/"00-cube-web.conf"
    for p in (sso/"brand/assets").iterdir():
        if p.is_file():
            yield p, LOCAL/"share/cube-brand"/p.name
    for name in ("flow.html", "user.html", "admin.html"):
        yield sso/"brand"/name, LAB/"auth/custom-templates/if"/name


class Undo:
    """Snapshot only managed code/configuration. Never copy live database files here."""
    def __init__(self, folder):
        self.folder = folder
        self.saved = {}

    def keep(self, p):
        if p in self.saved:
            return
        backup = self.folder / str(len(self.saved))
        if p.is_symlink():
            self.saved[p] = ("link", p.readlink())
        elif p.is_file():
            shutil.copy2(p, backup)
            self.saved[p] = ("file", backup)
        else:
            require(not p.exists(), "目标应为文件")
            self.saved[p] = ("absent", None)

    def copy(self, src, dest, mode=0o644):
        require(not dest.is_symlink(), "拒绝覆盖链接 " + str(dest))
        if dest.is_file() and src.read_bytes() == dest.read_bytes():
            return
        self.keep(dest)
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        run("install", "-m", oct(mode)[2:], src, dest)

    def restore(self):
        for path, (kind, old) in reversed(self.saved.items()):
            if kind == "file":
                require(not path.is_symlink(), "恢复路径异常")
                shutil.copy2(old, path)
            else:
                path.unlink(missing_ok=True)
                if kind == "link":
                    path.symlink_to(old)


def ldap_ipv4(undo):
    """Update only the managed domain, preserving the host's bind credentials."""
    require(SSSD.is_file() and not SSSD.is_symlink(), "SSSD 配置缺失或为链接")
    text = SSSD.read_text()
    sections = re.split(r"(?m)(?=^\[)", text)
    cube = [i for i, section in enumerate(sections) if section.startswith("[domain/cube]\n")]
    require(len(cube) == 1, "SSSD 管理域缺失或重复")
    idx = cube[0]
    orders = re.findall(r"(?im)^\s*lookup_family_order\s*=\s*(\S+)", sections[idx])
    if orders:
        require(orders == ["ipv4_only"], "请先核对 Cube 管理域的 LDAP 地址族配置")
        return
    sections[idx] = sections[idx].replace("[domain/cube]\n", "[domain/cube]\nlookup_family_order = ipv4_only\n", 1)
    undo.keep(SSSD)
    write(SSSD, "".join(sections), SSSD.stat().st_mode & 0o777)


def ssh_password_policy(ctx, root, undo):
    # Existing nodes already have the account helper. Avoid rerunning first boot
    # and preserve the original ssh-before snapshot for future removal.
    files = ctx.state["ssh_files"]
    key = str(SSHD_PAM)
    require(SSHD_PAM.is_file() and not SSHD_PAM.is_symlink()
            and m.digest(SSHD_PAM) == files.get(key), "SSH 配置已变更，请人工核对 " + key)
    undo.keep(SSHD_PAM)
    run("python3", "-I", root / "cube-portal/management/ssh/password_policy.py")
    files[key] = m.digest(SSHD_PAM)


def install(ctx, root, undo, *, converting=False):
    ssh_password_policy(ctx, root, undo)
    ldap_ipv4(undo)
    for prefix in ("cube-portal", "cube-sso", "cube-compute"):
        for src in (root / prefix).rglob("*"):
            if src.is_file() and "__pycache__" not in src.parts:
                dest = LAB / src.relative_to(root)
                undo.copy(src, dest, src.stat().st_mode & 0o777)
    for src, dst in linked_files(root):
        mode = (dst.stat().st_mode & 0o777) if dst.exists() else 0o644
        undo.copy(src, dst, mode)
    for src in (root / "cube-portal/edge").glob("*"):
        if src.is_file() and (LAB / "edge" / src.name).is_file():
            undo.copy(src, LAB / "edge" / src.name, src.stat().st_mode & 0o777)
    for name in ctx.state["managed_units"]:
        matches = list(root.glob("cube-*/**/" + name))
        if len(matches) == 1:
            undo.copy(matches[0], SYSTEMD/name)
    tls_paths(ctx, undo)
    site = m.site_env(ctx.config)
    import shlex
    undo.keep(LAB/"site")
    write(LAB/"site", "".join(f"export {k}={shlex.quote(v)}\n" for k, v in site.items()))
    internal = m.template("internal", dict(site, LDAP=m.ldap_net()))
    for path in (NGINX/"internal.conf", LAB/"guard/internal.conf", LAB/"internal.template"):
        undo.keep(path)
    write(NGINX/"internal.conf", internal, 0o644)
    write(LAB/"guard/internal.conf", internal)
    undo.copy(m.TEMPLATES/"internal.template", LAB/"internal.template", 0o600)
    if not converting:
        undo.keep(pg.folder(ctx)/"compose.yaml")
        undo.keep(pg.folder(ctx)/"passwd")
        pg.config(ctx)
    for name in ("auth", "ldap"):
        undo.keep(LAB/name/"compose.yaml")
        m.configure_compose(ctx, name)
    if ctx.config["bmc"]["enabled"]:
        undo.copy(root/"bmc.yaml", LAB/"bmc.yaml", 0o600)
        for name in ("directory.py", "runtime.py"):
            undo.copy(ctx.source("BMC")/name, LIB/"cube-bmc"/name)
        path = RADIUS/"compose.yaml"
        cfg = yaml.safe_load(path.read_text())
        cfg["services"]["radius"]["logging"] = logging_config()
        cfg["services"]["radius"]["image"] = yaml.safe_load((root/"bmc.yaml").read_text())["image"]
        undo.keep(path)
        write(path, yaml.safe_dump(cfg))
    for name in ("install.py", "package.tgz"):
        undo.keep(JOIN/name)
    for project, folder in m.projects(ctx):
        m.compose(project, folder, "config", "--quiet")
    run("nginx", "-t")


def stamp(ctx):
    state = ctx.state
    state["management_config"] = m.config_id(ctx)
    for name in state["sites"]:
        state["sites"][name] = m.digest(NGINX/name)
    for name in state["managed_units"]:
        state["managed_units"][name] = m.digest(SYSTEMD/name)
    state["compose_hashes"] = {str(folder/"compose.yaml"): m.digest(folder/"compose.yaml")
                               for _, folder in m.projects(ctx)}


def apply(ctx, previous):
    # The upgrade has stopped all writers. Preserve the state and code until checks pass.
    old = copy.deepcopy(ctx.state)
    root = Path(ctx.stage.name)
    undo = Undo(root)
    started = False
    conversion = None if ctx.state.get("pg_container") else pg.Upgrade(ctx)
    try:
        if conversion:
            conversion.dump(undo)
        install(ctx, root, undo, converting=bool(conversion))
        run("systemctl", "daemon-reload")
        pg.start(ctx)
        if conversion:
            conversion.restore()
        migrate(ctx)
        m.install_inbox(ctx, undo)
        stamp(ctx)
        m.reload_nginx()
        started = True
        m.start(ctx)
        if SSSD in undo.saved:
            run('systemctl', 'restart', 'sssd')
        m.join_package(ctx)
        m.verify(ctx)
        m.password_recovery(ctx)
    except BaseException as error:
        try:
            if started:
                m.stop(ctx)
            if conversion:
                conversion.rollback()
            elif started and ctx.auth_changes:
                raise RuntimeError("认证数据库可能已迁移，需要整套恢复")
            undo.restore()
            if SSSD in undo.saved:
                run('systemctl', 'restart', 'sssd')
            ctx.config = ctx.previous_config
            ctx.state.clear()
            ctx.state.update(old)
            run("systemctl", "daemon-reload")
            m.reload_nginx()
            if old["status"] == "running":
                m.start(ctx)
            elif old.get("pg_container"):
                m.compose(pg.PROJECT, pg.folder(ctx), "stop", "-t", "90")
            else:
                # The stopped legacy installation still needs its 16 container
                # and mount restored, without starting the application.
                if conversion and conversion.moved:
                    m.compose("auth", LAB/"auth", "create")
                run("systemctl", "stop", m.pg_unit(ctx))
            m.verify(ctx)
            ctx.save()
        except BaseException as recovery:
            ctx.state["maintenance_failed"] = True
            ctx.save()
            raise RuntimeError("自动恢复未通过核验，请用冷备份成套恢复") from recovery
        raise RuntimeError(f"更新失败，已恢复旧程序与配置。{error}") from error
    finally:
        ctx.stage.cleanup()


def local_config_only(ctx, previous):
    """Reload changed HTTPS/SMTP inputs without stopping either database."""
    if ctx.action != "up" or ctx.state["status"] != "running" or not previous:
        return False
    changed = {k for k in ctx.target if previous.get(k) != ctx.target[k]}
    fields = {k for k in ctx.config.keys() | ctx.previous_config.keys()
              if ctx.config.get(k) != ctx.previous_config.get(k)}
    return (changed <= {"config", "files"} and fields <= {"smtp", "tls", "client_cache", "footer_text"}
            and not any(k.startswith("cloudflare.") for k in ctx.target["files"]))


def reconfigure(ctx, previous):
    root = Path(ctx.stage.name)
    undo = Undo(root)
    old = ctx.state["management_config"]
    smtp = (ctx.config["smtp"] != ctx.previous_config["smtp"] or
            previous["files"].get("smtp.password_file") != ctx.target["files"].get("smtp.password_file"))
    tls = (ctx.config["tls"] != ctx.previous_config["tls"] or any(
        previous["files"].get("tls."+k) != ctx.target["files"].get("tls."+k)
        for k in ("certificate", "private_key")))
    try:
        if ctx.config.get("footer_text", "") != ctx.previous_config.get("footer_text", ""):
            undo.copy(root/"cube-portal/policy/index.html", LOCAL/"share/cube-sessions/index.html", 0o644)
        if smtp:
            for path in (LAB/"guard/smtp", LAB/"cube-portal/credentials/smtp"):
                undo.copy(root/"cube-portal/credentials/smtp", path, 0o600)
            run("systemctl", "restart", "cube-policy.service")
        if tls:
            tls_paths(ctx, undo)
            m.reload_nginx()
        m.health(ctx)
        if smtp:
            m.password_recovery(ctx)
        ctx.state["management_config"] = m.config_id(ctx)
    except BaseException:
        undo.restore()
        ctx.state["management_config"] = old
        if smtp:
            run("systemctl", "restart", "cube-policy.service")
        if tls:
            m.reload_nginx()
        raise
    finally:
        ctx.stage.cleanup()


def tls_paths(ctx, undo):
    for key, name in (("certificate", "web.crt"), ("private_key", "web.key")):
        path = LAB / name
        if str(path.readlink()) != ctx.config["tls"][key]:
            undo.keep(path)
            path.unlink()
            path.symlink_to(ctx.config["tls"][key])
