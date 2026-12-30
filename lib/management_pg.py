"""Toolkit-owned PostgreSQL servers. Host clients use Linux peer credentials."""
from pathlib import Path
import os
import pwd
import shutil
import subprocess
import tempfile

import yaml

import db_images
import management as m
from container_logs import logging_config

SOCKET = Path("/var/lib/cube-portal-socket")
PROJECT = "cube-portal-pg"
MAJOR = "18"
DATA = "/var/lib/postgresql"
SUFFIX = MAJOR + "/docker"
ROLES = ("cube-policy", "cube-check", "cube-roles", "root")


def portal(ctx):
    return ctx.data / "portal-pg/db"


def auth(ctx):
    return ctx.data / "lab/auth/database"


def folder(ctx):
    return ctx.data / "lab" / PROJECT


def users():
    # DynamicUser=yes honours a pre-existing local account. Pin cube-roles so the
    # container's NSS lookup can map the UID in SO_PEERCRED even after a reboot.
    names = ("postgres", *ROLES)
    records = {}
    for name in names:
        if not any(line.startswith(name + ":") for line in Path("/etc/passwd").read_text().splitlines()):
            m.require(name != "root", "本机缺少 root")
            m.run("useradd", "-r", "-M", "-U", "-s", "/usr/sbin/nologin", name)
        records[name] = pwd.getpwnam(name)
    m.require(len({p.pw_uid for p in records.values()}) == len(records), "数据库账号 UID 冲突")
    return records


def account_map(records):
    return "".join(f"{n}:x:{p.pw_uid}:{p.pw_gid}::/tmp:/usr/sbin/nologin\n"
                   for n, p in records.items())


def config(ctx):
    records = users()
    owner = records["postgres"]
    path = folder(ctx)
    path.mkdir(mode=0o700, exist_ok=True)
    m.require(path.resolve() == path and SOCKET.resolve() == SOCKET, "数据库路径异常")
    m.write(path / "passwd", account_map(records), 0o644)
    SOCKET.mkdir(mode=0o755, exist_ok=True)
    os.chown(SOCKET, owner.pw_uid, owner.pw_gid)
    SOCKET.chmod(0o755)
    storage = portal(ctx)
    storage.parent.mkdir(mode=0o700, exist_ok=True)
    storage.mkdir(mode=0o700, exist_ok=True)
    m.require(storage.resolve() == storage, "数据库目录不符")
    os.chown(storage, owner.pw_uid, owner.pw_gid)
    # PG18 declares /var/lib/postgresql as VOLUME. Bind its parent rather than
    # just PGDATA to avoid creating an untracked volume.
    script = (
        'if [ ! -f "$$PGDATA/PG_VERSION" ]; then '
        'initdb -D "$$PGDATA" --auth-local=peer --auth-host=reject --encoding=UTF8 --locale=C.UTF-8; fi; '
        'exec postgres -D "$$PGDATA" -c listen_addresses= -c timezone=Asia/Shanghai -c log_timezone=Asia/Shanghai '
        f'-c unix_socket_directories=/var/run/postgresql -p {m.PORT}'
    )
    db = dict(
        image=db_images.image(ctx, "postgres"),
        user=f"{owner.pw_uid}:{owner.pw_gid}",
        environment={"TZ": "Asia/Shanghai", "PGDATA": f"{DATA}/{SUFFIX}"},
        network_mode="none",
        entrypoint=["/bin/bash", "-eu", "-c", script],
        container_name=m.sso_name(ctx, "portal-pg"),
        labels={m.LABEL: ctx.instance},
        restart="unless-stopped",
        logging=logging_config(),
        healthcheck=dict(test=["CMD", "pg_isready", "-p", m.PORT, "-U", "postgres"],
                         interval="2s", timeout="5s", retries=90),
        volumes=[f"{storage}:{DATA}", f"{SOCKET}:/var/run/postgresql", "./passwd:/etc/passwd:ro"],
    )
    m.write(path / "compose.yaml", yaml.safe_dump({"services": {"portal-pg": db}}))
    ctx.state["pg_passwd"] = m.digest(path / "passwd")


def sql(*args):
    return ["runuser", "-u", "postgres", "--", "psql", "-XqAt", "-h", str(SOCKET),
            "-p", m.PORT, "-v", "ON_ERROR_STOP=1", *args]


def start(ctx):
    m.compose(PROJECT, folder(ctx), "up", "-d", "--wait", "--wait-timeout", "210")
    actual = m.run(*sql("-c", "show data_directory"), cwd="/")
    m.require(actual == DATA + "/" + SUFFIX, "Portal 数据目录不符")


def create_roles():
    for role in ROLES:
        if not m.run(*sql("-c", f"SELECT 1 FROM pg_roles WHERE rolname='{role}'"), cwd="/"):
            m.run(*sql("-c", f'CREATE ROLE "{role}" LOGIN'), cwd="/")


def check(ctx):
    m.require(ctx.state["pg_version"] == MAJOR, "PostgreSQL 版本不匹配")
    for path in (portal(ctx), auth(ctx)):
        data = path / SUFFIX
        m.require(data.resolve() == data and (data / "PG_VERSION").read_text().strip() == MAJOR,
                  "PostgreSQL 主版本不符")
    file = folder(ctx) / "passwd"
    m.require(file.resolve() == file and m.digest(file) == ctx.state["pg_passwd"]
              and file.read_text() == account_map({name: pwd.getpwnam(name) for name in ("postgres", *ROLES)}),
              "Portal 数据库的本机身份映射变化")


def prepare(ctx):
    if ctx.state.get("pg_container"):
        return
    m.require(ctx.state.get("pg_version") == "17" and
              (auth(ctx) / "PG_VERSION").read_text().strip() == "16",
              "仅支持从原 Toolkit PostgreSQL 16/17 迁移")
    m.require(not SOCKET.exists() and not SOCKET.is_symlink() and not folder(ctx).exists(),
              "Portal PostgreSQL 路径冲突")
    size = int(m.run("du", "-sb", portal(ctx)).split()[0]) + int(m.run("du", "-sb", auth(ctx)).split()[0])
    m.require(shutil.disk_usage(ctx.root).free > size * 3, "请预留足够的数据库转换与回退空间")
    m.require(not m.run("docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={PROJECT}"),
              "Portal 数据库容器冲突")


def transfer(path, args, *, restore=False):
    with path.open("rb" if restore else "xb") as stream:
        opts = {"stdin": stream} if restore else {"stdout": stream}
        subprocess.run(args, cwd="/", check=True, **opts)


class Upgrade:
    """Use logical exports under a maintenance stop. No reuse of old PGDATA."""
    def __init__(self, ctx):
        self.ctx = ctx
        self.native = m.pg_unit(ctx)
        self.old_start = m.PG_CONF / ctx.state["pg_version"] / "cube/start.conf"
        self.moved = []
        self.unmounted = False
        self.work = Path(tempfile.mkdtemp(prefix="pg-convert-", dir=ctx.runtime))
        self.sso = m.sso_name(ctx, "postgresql")
        self.portal = m.sso_name(ctx, "portal-pg")

    def dump(self, undo):
        ctx = self.ctx
        m.assert_databases_stopped(ctx)
        m.run("systemctl", "start", self.native)
        try:
            transfer(self.work / "portal.dump", ["runuser", "-u", "postgres", "--", "pg_dump",
                                                   "-h", "/run/postgresql", "-p", m.PORT, "-Fc", "cube_portal"])
        finally:
            m.run("systemctl", "stop", self.native)
        m.compose("auth", m.LAB/"auth", "up", "-d", "--wait", "--no-recreate", "postgresql")
        try:
            transfer(self.work / "sso.dump", ["docker", "exec", self.sso, "sh", "-ec",
                                              'pg_dump -Fc -U "$POSTGRES_USER" "$POSTGRES_DB"'])
        finally:
            m.compose("auth", m.LAB/"auth", "stop", "-t", "90", "postgresql")
        m.assert_databases_stopped(ctx)
        undo.keep(self.old_start)
        m.write(self.old_start, "manual\n", 0o644)
        link = m.SYSTEMD / "multi-user.target.wants" / m.PG_MOUNT_UNIT
        if link.is_symlink() and link.resolve() == m.SYSTEMD / m.PG_MOUNT_UNIT:
            undo.keep(link)
            link.unlink()
        m.run("systemctl", "stop", m.PG_MOUNT_UNIT)
        self.unmounted = True
        for src, target in ((auth(ctx), "sso16"), (portal(ctx), "portal17")):
            src.rename(self.work / target)
            self.moved.append((src, target))
            src.mkdir(mode=0o700)
            if target == "sso16":
                # The PG18 entrypoint owns only PGDATA. Its unprivileged user
                # needs to traverse the root-owned bind root under LAB.
                src.chmod(0o711)
        ctx.state.update(pg_version=MAJOR, pg_container=True)
        config(ctx)
        ctx.state["management_dirs"] = {
            k: m.stamp(Path(k)) for k in ctx.state["management_dirs"]
        }

    def restore(self):
        ctx = self.ctx
        create_roles()
        m.run(*sql("-c", "CREATE DATABASE cube_portal"), cwd="/")
        m.run(*sql("-c", 'REVOKE ALL ON DATABASE cube_portal FROM PUBLIC; GRANT CONNECT ON DATABASE cube_portal TO "cube-policy","root","cube-check","cube-roles"'), cwd="/")
        transfer(self.work / "portal.dump", ["docker", "exec", "-i", self.portal,
            "pg_restore", "-U", "postgres", "-p", m.PORT, "-e", "--single-transaction", "-d", "cube_portal"], restore=True)
        m.compose("auth", m.LAB/"auth", "up", "-d", "--wait", "postgresql")
        transfer(self.work / "sso.dump", ["docker", "exec", "-i", self.sso, "sh", "-ec",
            'pg_restore -U "$POSTGRES_USER" --single-transaction -d "$POSTGRES_DB"'], restore=True)

    def rollback(self):
        if self.unmounted:
            m.run("systemctl", "start", m.PG_MOUNT_UNIT)
        if not self.moved:
            return
        if self.ctx.state.get("pg_container"):
            if (folder(self.ctx)/"compose.yaml").is_file():
                m.compose(PROJECT, folder(self.ctx), "down")
            m.compose("auth", m.LAB/"auth", "stop", "-t", "90", "postgresql")
            if folder(self.ctx).exists():
                folder(self.ctx).rename(self.work/"failed-configuration")
            if SOCKET.exists():
                SOCKET.rmdir()
        for src, old in self.moved:
            if src.exists():
                src.rename(self.work / ("failed-" + old))
            (self.work / old).rename(src)
