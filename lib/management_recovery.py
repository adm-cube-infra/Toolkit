"""Rebuild only this management installation on a clean Debian host."""

import json
import os
from pathlib import Path
import pwd
import re
import tarfile
from uuid import uuid4

import host_identity
import management as m
import management_pg as pg
from management import require, run, write

# Never archive unrelated /etc contents or restore a whole host's passwd/PAM files.
# install_ssh() re-materializes the latter against the destination's local accounts.
PROGRAMS = (
    "lib/cube-addresses", "lib/cube-policy", "lib/cube-relay.py", "lib/cube-links",
    "lib/cube-roles.py", "lib/cube-check.py", "lib/cube-edge.py", "lib/cube-slo.py",
    "lib/cube-hub.py", "sbin/cube-links-node", "share/cube-brand", "share/cube-join",
    "share/cube-sessions",
)
SERVICE_USERS = ("postgres", "cube-policy", "cube-check")
ROLE_STATE = Path("/var/lib/private/cube-roles")


def accounts():
    for row in Path("/etc/passwd").read_text().splitlines():
        user, _, _, _, label, home, shell = row.split(":")
        match = re.fullmatch("Cube enrollment c([1-9][0-9]{0,2})", label)
        if match and user == "cube-watch" + match[1]:
            require(home == "/var/lib/" + user and shell == "/bin/sh",
                    "节点回传账号信息不符 " + user)
            yield user


def watch_key(name):
    require(re.fullmatch("cube-watch[1-9][0-9]{0,2}", name), "节点回传账号无效")
    return Path("/var/lib") / name / ".ssh/authorized_keys"


def metadata(ctx):
    result = {}
    for name in SERVICE_USERS:
        pw = pwd.getpwnam(name)
        result[name] = [pw.pw_uid, pw.pw_gid]
    return dict(accounts=result, watch=sorted(accounts()), host_key=host_identity.verified())


def paths(ctx):
    version = ctx.state["pg_version"]
    require(re.fullmatch("[0-9]+", version), "数据库版本无效")
    if not ctx.state.get("pg_container"):
        yield m.PG_CONF / version / "cube"
    yield m.CA
    for name in ("cube-addresses.yaml", "cube-policy", "cube-links"):
        yield Path("/etc") / name
    for name in ("cube-addresses", "cube-policy", "cube-check", "cube-links"):
        yield Path("/var/lib") / name
    # systemd's /var/lib/cube-roles is a link to this DynamicUser state.
    yield ROLE_STATE
    for name in PROGRAMS:
        yield Path("/usr/local") / name
    if ctx.config["bmc"]["enabled"]:
        yield m.RADIUS
        yield Path("/usr/local/lib/cube-bmc")
    if ctx.config["smtp"]["mode"] == "sink":
        yield Path("/usr/local/lib/cube-inbox.py")
    for name in ("cube-web.inc", "cube-brand.inc", "cube-jwks.inc"):
        yield m.NGINX.parent / name
    for name in m.SITES:
        yield m.NGINX / name
    for name in ctx.state["managed_units"]:
        require(re.fullmatch(r"cube-[a-z0-9-]+@?\.(?:service|timer|socket)", name),
                "管理服务单元名无效")
        yield m.SYSTEMD / name


def check_keys(ctx, data):
    lab = data / "lab"
    for name, field in (("web.crt", "certificate"), ("web.key", "private_key")):
        ref = lab / name
        require(ref.is_symlink() and str(ref.readlink()) == ctx.config["tls"][field],
                "Web TLS 文件必须链接到已登记的外部凭据")
    # Refuse older rollback archives that copied every file from /etc/ssh.
    rollback = lab / "m-ssh-before.tar"
    if rollback.exists():
        require(rollback.resolve() == rollback and rollback.is_file(), "SSH 回滚包路径无效")
        with tarfile.open(rollback) as tar:
            require(not any(re.fullmatch(r"ssh_host_.*_key", Path(x.name).name) for x in tar),
                    "SSH 回滚包包含主机私钥，请先安全移除其中的私钥副本")


def backup_files(ctx):
    require(ctx.state["status"] != "removed" and not ctx.state.get("recovery_pending"),
            "请先完成管理端恢复再执行冷备份")
    check_keys(ctx, ctx.data)
    selected = list(paths(ctx)) + [watch_key(user) for user in accounts()]
    for path in selected:
        require(path.resolve() == path, "备份路径异常 " + str(path))
    for path in paths(ctx):
        require(path.exists() or path == Path("/var/lib/cube-links"), "缺少管理端组件 " + str(path))
    return [p for p in selected if p.exists()]


def staged(system, path):
    source = system / path.relative_to("/")
    require(source.resolve() == source, "恢复材料路径异常 " + str(path))
    return source


def check_restore(ctx, old_root, system, data):
    site = ctx.restore_metadata
    state = ctx.state
    require(state.get("management_ready") and state["core_ids"]["management"] == ctx.instance,
            "管理端备份未就绪或 UUID 不匹配")
    if not hasattr(ctx, "restore_host_key"):
        ctx.restore_host_key = host_identity.confirm(site["host_key"])
    else:
        require(ctx.restore_host_key == host_identity.verified(),
                "恢复前核对的 SSH 主机密钥已变化，请重新核对")
    require(set(site["accounts"]) == set(SERVICE_USERS), "管理服务账号清单不全")
    for pair in site["accounts"].values():
        require(len(pair) == 2 and all(type(n) is int and n > 0 for n in pair),
                "管理服务账号标识无效")
    version = state["pg_version"]
    suffix = "/" + pg.SUFFIX if state.get("pg_container") else ""
    for path in (() if suffix else m.pg_files(ctx, version)):
        require(not path.exists() and path.resolve() == path, "数据库挂载单元冲突")
    for loc in ("lab/.instance", "lab/auth/.env", f"lab/auth/database{suffix}/PG_VERSION",
                "lab/guard/installation.key", "lab/cube-portal/instance.json", "lab/ca.crt",
                "lab/auth/cube-instance.json", "lab/ldap/compose.yaml", "lab/auth/compose.yaml",
                "lab/ldap/ldap.env", "lab/reader", "lab/tls.crt", "lab/tls.key", "lab/ca.key",
                "lab/guard/config", "lab/guard/posix", "lab/guard/portal", "lab/guard/edge/sender",
                "lab/guard/mail-key", "lab/guard/slo-console",
                f"portal-pg/db{suffix}/PG_VERSION", f"portal-pg/db{suffix}/global/pg_control",
                f"lab/auth/database{suffix}/global/pg_control"):
        p = data / loc
        require(p.resolve() == p and p.is_file() and p.stat().st_size, "缺少 " + loc)
    if suffix:
        require(version == pg.MAJOR and
                (data / f"lab/auth/database{suffix}/PG_VERSION").read_text().strip() == pg.MAJOR,
                "SSO 数据库主版本不符")
    check_keys(ctx, data)
    sso = json.loads((data / "lab/auth/cube-instance.json").read_text())
    portal = json.loads((data / "lab/cube-portal/instance.json").read_text())
    require((data / "lab/.instance").read_text().strip() == ctx.instance and
            (data / f"portal-pg/db{suffix}/PG_VERSION").read_text().strip() == version and
            (data / "lab/guard/installation.key").stat().st_size == 32 and
            len(bytes.fromhex(sso["key"])) == 32 and
            dict(portal, sso=sso["instance"]) == state["core_ids"],
            "管理端数据库、安装密钥或实例不符")
    for loc in ("portal-pg/db" + suffix, "lab/auth/database" + suffix):
        require(not (data / loc / "postmaster.pid").exists(), "归档并非完整的冷备份")
    m.check_environment(ctx)
    m.empty_host(ctx, restoring=True)
    for path in paths(ctx):
        require(not path.exists() and path.resolve() == path, "恢复目标冲突 " + str(path))
        if path == Path("/var/lib/cube-links"):
            continue
        require(staged(system, path).exists(), "缺少管理端组件 " + str(path))
    for name in m.SITES:
        require(m.digest(staged(system, m.NGINX / name)) == state["sites"][name],
                "站点与部署记录不符 " + name)
    for name, sha in state["managed_units"].items():
        require(m.digest(staged(system, m.SYSTEMD / name)) == sha,
                "服务单元与部署记录不符 " + name)
    for project, folder in m.projects(ctx):
        old = folder / "compose.yaml"
        new = (staged(system, old) if folder == m.RADIUS
               else data / "lab" / project / "compose.yaml")
        require(m.digest(new) == state["compose_hashes"][str(old)],
                "Compose 清单与部署记录不符 " + project)
    for name in site["watch"]:
        home = watch_key(name).parent.parent
        require(not home.exists() and home.resolve() == home, "节点回传目录冲突")
    reserved = set(site["watch"]) | set(SERVICE_USERS[1:]) | {"cube-sudo-m", "cube-roles"}
    for file in ("/etc/passwd", "/etc/group"):
        require(not reserved.intersection(row.split(":")[0] for row in Path(file).read_text().splitlines()),
                "管理端服务账号或组已被占用")


def remap(tree, old, new):
    uids = {old[name][0]: new[name][0] for name in old}
    gids = {old[name][1]: new[name][1] for name in old}

    def adjust(path):
        info = path.lstat()
        mapped = (uids.get(info.st_uid, info.st_uid), gids.get(info.st_gid, info.st_gid))
        if mapped != (info.st_uid, info.st_gid):
            os.chown(path, *mapped, follow_symlinks=False)

    adjust(tree)
    if not tree.is_symlink() and tree.is_dir():
        for root, dirs, files in os.walk(tree):
            for name in dirs + files:
                adjust(Path(root) / name)


def use_watch_accounts(site, system):
    for name in site["watch"]:
        key = watch_key(name)
        home = key.parent.parent
        run("useradd", "--system", "-M", "-c", "Cube enrollment c" + name.removeprefix("cube-watch"),
            "-d", home, "-s", "/bin/sh", name)
        run("install", "-d", "-m755", home, key.parent)
        source = staged(system, key)
        if source.is_file():
            run("install", "-m644", source, key)


def recover(ctx, old_root, system):
    # No new keys, instance registration or directory bootstrap during recovery.
    check_restore(ctx, old_root, system, ctx.data)
    m.prepare(ctx, restoring=True)
    state = ctx.state
    version = state["pg_version"]
    require(state.get("pg_container") and version == pg.MAJOR, "请用原版本恢复归档后再升级")
    pg.users()
    run("usermod", "-aG", "cube-policy", "www-data")
    old_accounts = ctx.restore_metadata["accounts"]
    new_accounts = metadata(ctx)["accounts"]
    remap(ctx.data / "portal-pg/db", old_accounts, new_accounts)
    m.LAB.symlink_to(ctx.data / "lab")
    # Never replay the old host's PAM or SSH rollback snapshot on a new host.
    # The first up runs install_ssh() against the new local account databases.
    for name in ("ssh-before", "m-ssh-before.tar", "cube-portal/management/before-activation.tar"):
        rollback = m.LAB / name
        if rollback.exists():
            rollback.rename(rollback.with_name(rollback.name + ".previous-" + str(uuid4())))
    pg.config(ctx)
    state["compose_hashes"][str(m.LAB/pg.PROJECT/"compose.yaml")] = m.digest(pg.folder(ctx)/"compose.yaml")
    for dst in paths(ctx):
        src = staged(system, dst)
        if not src.exists():
            continue
        require(dst.resolve() == dst and not dst.exists(), "恢复目标冲突 " + str(dst))
        if not dst.parent.exists():
            run("install", "-d", "-m700" if dst == ROLE_STATE else "-m755", dst.parent)
        run("cp", "-a", "--", src, dst)
        remap(dst, old_accounts, new_accounts)
    run("update-ca-certificates")
    use_watch_accounts(ctx.restore_metadata, system)
    run("systemctl", "daemon-reload")
    # Create stopped containers. Docker chooses a new internal LDAP network on a
    # blank host; do not serve the old address-based allowlist even briefly.
    for name, folder in m.projects(ctx):
        m.compose(name, folder, "create")
    if ctx.config["smtp"]["mode"] == "sink":
        m.install_inbox(ctx, restored=True)
        state["managed_units"]["cube-inbox.service"] = m.digest(m.SYSTEMD / "cube-inbox.service")
    internal = m.template("internal", dict(m.site_env(ctx.config), LDAP=m.ldap_net()))
    write(m.NGINX / "internal.conf", internal, 0o644)
    write(m.LAB / "guard/internal.conf", internal)
    state["sites"]["internal.conf"] = m.digest(m.NGINX / "internal.conf")
    run("nginx", "-t")
    state["management_dirs"] = {
        str(ctx.data / d): m.stamp(ctx.data / d)
        for d in ("lab", "lab/auth", "lab/auth/database", "lab/ldap", "portal-pg", "portal-pg/db")
    }
    state.update(recovery_pending=True, host_key=ctx.restore_host_key, status="stopped")
    m.verify(ctx)
    m.assert_databases_stopped(ctx)
