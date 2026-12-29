"""Run the Portal-rendered Compute installer locally. Never store a join token in argv."""

import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import ssl
import subprocess as sp
import urllib.request
from pathlib import Path

import host_identity
from main import canonical, require, write

BASE = Path("/root/lab/pre-cache")
UNITS = Path("/etc/systemd/system")
NODE = Path("/etc/cube-node-uuid")
BINDINGS = Path("/var/lib/cube-bindings")
TELEMETRY = Path("/etc/cube-telemetry")
TRAILER = "# toolkit-versions: "
FIXED = [
    "cube-agent.service",
    "cube-sessions.timer",
    "cube-links-recover.timer",
    "cube-addresses.timer",
]
AUTH_STACK = "pam.d/common-auth"
ETC = [
    AUTH_STACK,
    "nsswitch.conf",
    "pam.d/sshd",
    "pam.d/sudo",
    "pam.d/sudo-i",
    "pam.d/common-session",
    "pam.d/common-account",
    "ssh/sshd_config.d/60-cube.conf",
    "ssh/cube-external.conf",
    "sudoers.d/cube-compute-admins",
    "sudoers.d/cube-full",
    "sssd/sssd.conf",
    *[
        "pam.d/cube-" + k
        for k in (
            "auth",
            "external",
            "limited",
            "account",
            "session",
            "session-noninteractive",
        )
    ],
]


def local_check(ctx):
    require(Path("/etc/debian_version").read_text().startswith("13."), "需要 Debian 13")
    require(ctx.config.get("cache", str(BASE)) == str(BASE), "请使用默认节点安装目录")
    if NODE.exists():
        require(NODE.read_text().strip() == ctx.instance, "本机已有其他节点")
    if (BASE / "instance").exists():
        require(
            (BASE / "instance").read_text().strip() == ctx.instance,
            "本机已有其他节点缓存",
        )
    if not ctx.state:
        require(not NODE.exists() and not BASE.exists(), "拒绝接管既有计算节点")


def installed_identity(ctx):
    for path in (NODE, BASE / "instance", BINDINGS / "instance"):
        require(
            path.is_file() and not path.is_symlink()
            and path.read_text().strip() == ctx.instance,
            "计算节点 UUID 记录缺失或不一致 " + str(path),
        )
    for path in (BASE / "client", TELEMETRY, BASE / "completed", BASE / "before.tgz",
                 BASE / "watch", BASE / "stream"):
        require(path.is_file() and not path.is_symlink(), "缺少节点安装记录 " + str(path))
    client = (BASE / "client").read_text().strip()
    require(
        re.fullmatch("[a-f0-9]{64}", client) and client == TELEMETRY.read_text().strip(),
        "安装缓存与本机节点凭据不一致",
    )
    return digest(BASE / "client")


def check(ctx):
    local_check(ctx)
    if ctx.state.get("status") in ("running", "stopped"):
        installed_identity(ctx)
        if ctx.state.get("recovery_pending"):
            require(host_identity.verified() == ctx.state["recovery_host"], "恢复后 SSH 主机密钥再次变化")
        identity = api(ctx, "identity")
        if ctx.state.get("recovery_pending"):
            ctx.recovery_management = identity["management_host_key"]
            print("门户确认的管理节点 SSH 指纹", host_identity.fingerprint(ctx.recovery_management))


def split_installer(script):
    body, _, last = script.rstrip("\n").rpartition("\n")
    if last.startswith(TRAILER):
        return body.rstrip("\n"), json.loads(last[len(TRAILER):])
    return script.rstrip("\n"), None


class ManagementHTTPS(urllib.request.HTTPSHandler):
    """Keep Host, SNI and CA validation while dialing the LAN-only IPv4 listener."""

    def https_open(self, req):
        return self.do_open(http.client.HTTPSConnection, req, context=self._context,
                            source_address=("0.0.0.0", 0))


def management_open(req, *, timeout, context=None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         ManagementHTTPS(context=context))
    return opener.open(req, timeout=timeout)


def download(ctx, existing=None):
    url = ctx.config["portal"].rstrip("/") + "/join/install.py"
    with management_open(url, timeout=30) as resp:
        require(resp.geturl() == url, "安装器下载地址发生变化")
        raw = resp.read()
    sha = hashlib.sha256(raw).hexdigest()
    script = raw.decode()
    body, versions = split_installer(script)
    require(versions, "请先在管理机发布含版本记录的接入包")
    require(
        versions == ctx.target["versions"],
        "接入包版本与 Compute、Portal 锁不符，请先更新管理机",
    )
    expected = ctx.config["installer_sha256"]
    if sha != expected:
        # A registered node can advance its original pin without a new ticket.
        require(
            existing and expected == ctx.previous_config["installer_sha256"]
            and digest(existing) == expected,
            "安装器摘要不符，请核对门户版本",
        )
        if body != split_installer(existing.read_text())[0]:
            source = (ctx.source("Compute") / "join/install.py").read_text()
            recovery = re.search(r'^recovery = "([a-z_][a-z0-9_.-]{0,31})"$', body, re.M)
            require(recovery, "安装器应急账号无效")
            rendered = source.replace(
                "https://portal-test.internal.example.org/join/",
                ctx.config["portal"].rstrip("/") + "/join/",
            ).replace('recovery = "user"', recovery[0])
            require(body == rendered.rstrip("\n"), "安装器与锁定的 Compute 源码不符")
    try:
        compile(script, "install.py", "exec")
    except SyntaxError as error:
        raise ValueError("安装器语法错误") from error
    return script, sha


def prepare(ctx):
    if ctx.state["status"] in ("running", "stopped"):
        return
    sp.run(["apt-get", "update"], check=True)
    sp.run(
        [
            "apt-get",
            "install",
            "-y",
            "python3",
            "ca-certificates",
            "sudo",
            "openssh-server",
            "git",
        ],
        check=True,
    )
    script, _ = download(ctx)
    write(ctx.data / "install.py", script)


def api(ctx, op):
    host = host_key()
    data = dict(
        op=op,
        instance=ctx.instance,
        client=(BASE / "client").read_text().strip(),
        id=Path("/etc/cube-node").read_text().strip(),
        host=host,
    )
    if op == "collectors":
        data["stream_pub"] = " ".join((BASE / "stream.pub").read_text().split()[:2])
    req = urllib.request.Request(
        ctx.config["portal"].rstrip("/") + "/join/register",
        data=json.dumps(data).encode(),
        headers={"Content-Type": "application/json"},
    )
    trust = ssl.create_default_context()
    if ctx.state.get("recovery_pending"):
        trust.load_verify_locations(cafile=str(CA))
    with management_open(req, timeout=30, context=trust) as resp:
        r = json.load(resp)
    require(r["instance"] == ctx.instance and r["id"] == data["id"], "管理端身份不符")
    return r


def digest(p):
    require(not p.is_symlink(), "拒绝操作符号链接 " + str(p))
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None


def snapshot(ctx):
    old = ctx.data / "before"
    for name in ETC:
        p = Path("/etc") / name
        target = old / name
        if digest(p):
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, target)
    ctx.state["snapshot"] = True
    ctx.save()


ACCOUNT = "pam.d/common-account"


def restore_account(ctx):
    # libpam-sss stays installed after remove. dpkg will not recreate its
    # profile. Only reapply the exact previously verified account stack.
    target = Path("/etc") / ACCOUNT
    expected = ctx.state["files"][ACCOUNT]
    current = digest(target)
    if current == expected:
        return
    require(current == digest(ctx.data / "before" / ACCOUNT), "PAM 已变更，请复核")
    saved = ctx.data / "installed-account"
    require(expected and digest(saved) == expected, "PAM 备份不符")
    write(target, saved.read_text())
    target.chmod(0o644)


def up(ctx):
    require(ctx.state["status"] not in ("running", "stopped"), "已接入节点请使用更新流程")
    if not ctx.state.get("snapshot"):
        snapshot(ctx)
    cmd = [
        "/usr/bin/python3",
        "-I",
        ctx.data / "install.py",
        "--instance",
        ctx.instance,
    ]
    token = ctx.config.get("token", "")
    if ctx.state["status"] == "removed":
        require(token, "请下载恢复令牌")
        restore_account(ctx)
        attempt = hashlib.sha256(token.encode()).hexdigest()
        previous = digest(BASE / "client")
        if ctx.state.get("attempt") != attempt:
            ctx.state.update(attempt=attempt, previous_client=previous)
            ctx.save()
        if ctx.state["previous_client"] == previous:
            cmd.append("--enroll")
    sp.run(cmd, input=token + "\n", text=True, start_new_session=True, check=True)
    installed_identity(ctx)
    require(digest(BASE / "cube-compute/join/install.py") == ctx.config["installer_sha256"],
            "接入包与安装器版本不一致，请核对管理机发布状态")
    ctx.state.pop("attempt", None)
    ctx.state.pop("previous_client", None)
    ctx.state["files"] = {name: digest(Path("/etc") / name) for name in ETC}
    ctx.save()


def health(ctx):
    sp.run(["sshd", "-t"], check=True)
    sp.run(["visudo", "-c"], check=True)
    units = FIXED + ctx.state.get("collector_units", [])
    system("start", *units)
    # systemctl is-active with multiple arguments succeeds if ANY unit is active.
    for unit in ["ssh", "sssd", *units]:
        system("is-active", "--quiet", unit)


def preflight(ctx, previous):
    require(ctx.state["status"] in ("running", "stopped"), "计算节点尚未安装")
    ctx.original_client = installed_identity(ctx)
    current = ctx.data / "install.py"
    require(digest(current) == ctx.previous_config["installer_sha256"], "本地安装器记录与原摘要不符")
    script, sha = download(ctx, current)
    old_body, old_versions = split_installer(current.read_text())
    versions = previous.get("versions", old_versions)
    changed = (
        ctx.action == "upgrade"
        or (versions is not None and versions != ctx.target["versions"])
        or old_body != split_installer(script)[0]
    )
    pending = ctx.state.get("applied_installer")
    require(not pending or pending == sha, "请先完成上一次更新的健康检查")
    if changed and not pending:
        for name in ETC:
            if name == AUTH_STACK and name not in ctx.state["files"]:
                continue  # RC12 did not yet manage common-auth.
            require(digest(Path("/etc") / name) == ctx.state["files"][name],
                    "登录配置已修改，请先核对 " + name)
    ctx.pending_installer = script, sha, changed


def unchanged(ctx):
    require(not ctx.state.get("applied_installer"), "有未完成的更新，请恢复更新目标并复核")
    if ctx.state.get("recovery_pending"):
        activate_restore(ctx)
        if ctx.state.get("recover_collectors"):
            collect(ctx)
        health(ctx)
        for key in ("recovery_pending", "recover_collectors", "recovery_host"):
            ctx.state.pop(key, None)
        (ctx.data / "restore-node.json").unlink(missing_ok=True)
        ctx.save()
        return
    health(ctx)


def update(ctx, previous):
    script, sha, changed = ctx.pending_installer
    current = ctx.data / "install.py"
    require(installed_identity(ctx) == ctx.original_client, "节点凭据已变化")
    if changed and ctx.state.get("applied_installer") != sha:
        if AUTH_STACK in ETC and AUTH_STACK not in ctx.state["files"]:
            # Take the baseline only once, including across an interrupted adoption.
            baseline = ctx.data / "before" / AUTH_STACK
            if not baseline.exists():
                baseline.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                shutil.copy2(Path("/etc") / AUTH_STACK, baseline)
        candidate = ctx.data / "update.py"
        write(candidate, script)
        print("使用原节点身份更新，请确认门户已进入维护并下发更新", flush=True)
        sp.run(
            ["/usr/bin/python3", "-I", candidate, "--instance", ctx.instance],
            stdin=sp.DEVNULL, start_new_session=True, check=True,
        )
        require(installed_identity(ctx) == ctx.original_client, "更新后节点凭据发生变化")
        require(digest(BASE / "cube-compute/join/install.py") == sha,
                "接入包与安装器版本不一致，请核对管理机发布状态")
        ctx.state["files"] = {name: digest(Path("/etc") / name) for name in ETC}
        ctx.state["applied_installer"] = sha
        ctx.save()
        candidate.unlink()
    health(ctx)
    write(current, script)
    ctx.config["installer_sha256"] = sha
    ctx.state.pop("applied_installer", None)


CA = Path("/usr/local/share/ca-certificates/cube.crt")
ADDRESS = Path("/etc/cube-addresses.yaml")
PUSH = Path("/etc/cube-push")
LABEL = Path("/etc/cube-node")
SSSD = Path("/etc/sssd/sssd.conf")
AUTH = Path("/root/.ssh/authorized_keys")
BIND_COMMAND = 'command="/usr/local/sbin/cube-links-node"'
CACHE = ("instance", "client", "completed", "watch", "watch.pub", "stream", "stream.pub",
         "cube-compute", "bindings", "nodeproof.py", "cloudflared")


def backup_paths(ctx):
    installed_identity(ctx)
    for unit in FIXED + ctx.state.get("collector_units", []) + [
        name.replace(".timer", ".service") for name in FIXED if name.endswith(".timer")
    ]:
        status = sp.check_output(["systemctl", "show", "-p", "ActiveState", "--value", unit], text=True)
        require(status.strip() == "inactive", "节点任务尚未停止 " + unit)
    require(not any((BINDINGS / p).exists() for p in ("undo", "keys", "keys.staging"))
            and not ctx.state.get("applied_installer"),
            "请先完成计算节点身份关联或升级")
    # Never archive before.tgz (it includes the machine's SSH private keys),
    # global authorized_keys, policy caches, or the temporary claim response.
    paths = [*(BASE / name for name in CACHE), NODE, BINDINGS, LABEL, PUSH, TELEMETRY, CA, ADDRESS, SSSD]
    for path in paths:
        require(path.resolve() == path and path.exists(), "节点材料缺失或被替换 " + str(path))
    return paths


def host_key():
    return " ".join(Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text().split()[:2])


def overrides():
    result = {}
    for line in sp.check_output(["sss_override", "user-find"], text=True).splitlines():
        fields = line.split(":")
        login = fields[0].removesuffix("@cube")
        require(re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", login) and len(fields) >= 6
                and fields[2].isdigit() and fields[3].isdigit() and fields[5].startswith("/"),
                "请复核 SSSD 本地身份映射")
        result[login] = [fields[2], fields[3], fields[5]]
        if len(fields) > 6 and fields[6]:
            result[login].append(fields[6])
    return result


def local_bindings(directory):
    # A local login (including parked accounts) is part of the host administrator's
    # backup, never copy passwd/shadow or recreate a user with somebody else's UID.
    accounts = {row[0]: row[2:] for row in (s.split(":") for s in Path("/etc/passwd").read_text().splitlines())}
    result = {}
    for path in directory.glob("*.json"):
        record = json.loads(path.read_bytes())
        held = "cubehold" + record["uid"]
        if held in accounts:
            row = accounts[held]
            require(row[-2:] == ["/nonexistent", "/usr/sbin/nologin"] and
                    any(s.startswith(held + ":!:") for s in Path("/etc/shadow").read_text().splitlines()),
                    "请检查本地占位账号 " + held)
            result[held] = row
        elif record["state"] in ("bound", "frozen"):
            raise ValueError("缺少本地占位账号 " + held)
        else:
            login = next((k for k, v in accounts.items() if v[0] == record["uid"]), None)
            require(login, "请先恢复解绑后的本地用户 " + record["uid"])
            result[login] = accounts[login]
    return result


def backup_metadata(ctx):
    lines = [s for s in AUTH.read_text().splitlines() if s.startswith("restrict,from=") and BIND_COMMAND in s]
    require(len(lines) == 1, "节点身份关联 SSH 公钥不唯一")
    key = lines[0].split(BIND_COMMAND + " ", 1)[1]
    require(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", key), "节点身份关联公钥异常")
    return dict(host_key=host_identity.verified(), linkkey=key, overrides=overrides(), local=local_bindings(BINDINGS))


def restore_check(ctx, old_root, system):
    local_check(ctx)
    md = ctx.restore_metadata
    ctx.recovery_host = host_identity.confirm(md["host_key"])
    for path in (BASE, NODE, BINDINGS, LABEL, PUSH, TELEMETRY, CA, ADDRESS, SSSD,
                 Path("/var/lib/cube-replica"), Path("/var/lib/misc/passwd.db"), Path("/var/lib/misc/group.db"),
                 Path("/usr/local/lib/cube-node"), Path("/usr/local/sbin/cube-links-node"),
                 *Path("/var/lib/sss/db").glob("cache_*.ldb"),
                 *(UNITS / name for name in FIXED + ctx.state.get("collector_units", []))):
        require(not path.exists() and path.resolve() == path, "已有身份或服务配置 " + str(path))
    require(AUTH.resolve() == AUTH and not (AUTH.exists() and BIND_COMMAND in AUTH.read_text()),
            "已有身份关联入口，请先复核")
    for name in ETC:
        require(digest(Path("/etc") / name) == digest(ctx.restore_data / "before" / name),
                "登录基线与原节点不一致，请复核 " + name)
    bindings = system / BINDINGS.relative_to("/")
    require(not (bindings / "undo").exists() and local_bindings(bindings) == md["local"],
            "请先按原 UID/GID 恢复节点本地用户与占位账号")
    for path in (NODE, BINDINGS / "instance", BASE / "instance"):
        require((system / path.relative_to("/")).read_text().strip() == ctx.instance,
                "备份中的计算节点 UUID 不符")
    for path in [*(BASE / name for name in CACHE), CA, ADDRESS, SSSD, PUSH / "node", PUSH / "hosts", LABEL]:
        require((system / path.relative_to("/")).exists(), "备份缺失节点材料 " + str(path))
    require((system / TELEMETRY.relative_to("/")).read_bytes() ==
            (system / BASE.relative_to("/") / "client").read_bytes(), "备份内节点凭据不符")
    installer = ctx.restore_data / "install.py"
    require(digest(installer) == ctx.config["installer_sha256"], "安装器与配置不符")
    login = re.search(r'^recovery = "([a-z_][a-z0-9_.-]{0,31})"$', installer.read_text(), re.M)
    require(login and any(s.startswith(login[1] + ":") for s in Path("/etc/passwd").read_text().splitlines()),
            "请先恢复本地应急登录账号")


def restore(ctx, old_root, system):
    # Only put back this node's private files. PAM, NSS, sudo and users remain untouched
    # until the Portal confirms this UUID/host key/credential during the next bin/up.
    BASE.mkdir(mode=0o700, parents=True)
    for path in [*(BASE / name for name in CACHE), NODE, BINDINGS, LABEL, PUSH, TELEMETRY, CA, ADDRESS]:
        source = system / path.relative_to("/")
        path.parent.mkdir(exist_ok=True, parents=True)
        if source.is_dir():
            shutil.copytree(source, path)
        else:
            shutil.copy2(source, path)
    # The connector must reacquire its configuration after systemd is rebuilt.
    (PUSH / "tunnel.sha").unlink(missing_ok=True)
    shutil.copy2(CA, BASE / "cube.crt")
    sp.run(["tar", "-czf", BASE / "before.tgz", "-C", "/", "etc/ssh", "etc/nsswitch.conf",
            "etc/pam.d", "etc/sudoers.d"], check=True)
    hosts = (PUSH / "hosts").read_text().strip().split()
    server = " ".join(hosts[1:3])
    require(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", server), "管理节点主机公钥无效")
    ldap = (system / SSSD.relative_to("/")).read_text()
    reader = re.search(r"^ldap_default_authtok[ \t]*=[ \t]*(.+)$", ldap, re.M)
    require(reader, "缺少 LDAP 读取凭据")
    data = dict(id=LABEL.read_text().strip(), instance=ctx.instance, watch=(PUSH / "node").read_text().strip(),
                hostkey=server, reader=reader[1], linkkey=ctx.restore_metadata["linkkey"])
    write(ctx.data / "restore-node.json", json.dumps(dict(config=data, sssd=ldap,
                                                        overrides=ctx.restore_metadata["overrides"])))
    ctx.state.update(recovery_pending=True, recovery_host=ctx.recovery_host, recover_collectors=bool(ctx.state.get("collector_units")),
                     collector_units=[])
    installed_identity(ctx)


def restore_overrides(saved):
    for name, fields in saved.items():
        require(len(fields) in (3, 4), "节点身份映射字段不完整")
        uid, gid, home = fields[:3]
        sp.run(["getent", "-s", "sss", "passwd", name + "@cube"], check=True, stdout=sp.DEVNULL)
        args = ["sss_override", "user-add", name + "@cube", "-u", uid, "-g", gid, "-h", home]
        if len(fields) == 4:
            args.extend(["-s", fields[3]])
        sp.run(args, check=True)
    require(overrides() == saved, "身份覆盖恢复不一致")


def activate_restore(ctx):
    # The normal enrollment client needs a transient ticket and changes the controller's
    # lifecycle state. Replay its pinned local install steps with the original credentials.
    payload = json.loads((ctx.data / "restore-node.json").read_bytes())
    config = BASE / "config.json"
    payload["config"]["hostkey"] = ctx.recovery_management
    write(config, json.dumps(payload["config"]))
    previous = os.umask(0o022)
    try:
        sp.run(["apt-get", "update"], check=True)
        sp.run(["apt-get", "install", "-y", "sudo", "openssh-server", "git"], check=True)
        sp.run(["bash", "cube-compute/join/packages"], cwd=BASE, check=True)
        if payload["overrides"]:
            write(SSSD, payload["sssd"])
            sp.run(["update-ca-certificates"], check=True)
            for name in ("nss", "pam", "ssh"):
                system("disable", "--now", "sssd-" + name + ".socket")
            system("restart", "sssd")
            restore_overrides(payload["overrides"])
        for script in ("configure", "services", "links"):
            sp.run(["bash", "cube-compute/join/" + script], cwd=BASE, check=True)
        ctx.state["files"] = {name: digest(Path("/etc") / name) for name in ETC}
        ctx.save()
    finally:
        os.umask(previous)
        config.unlink(missing_ok=True)


def system(*args):
    sp.run(["systemctl", *args], check=True)


def lifecycle(ctx, action):
    local_check(ctx)
    require(NODE.read_text().strip() == ctx.instance, "节点身份不一致")
    units = FIXED + ctx.state.get("collector_units", [])
    if action == "logs":
        sp.run(
            ["journalctl", "--no-pager", "-n", "100", "-u", "cube-agent"], check=True
        )
    elif action in ("start", "restart", "stop", "status"):
        if action == "status":
            system("show", "-p", "Id,ActiveState,Result", *units, "--no-pager")
        else:
            system(action, *units, "--no-pager")
    elif action == "remove":
        require(api(ctx, "check-remove")["ok"], "请先停用计算节点")
        for name, expected in ctx.state["files"].items():
            current = digest(Path("/etc") / name)
            require(
                current in (expected, digest(ctx.data / "before" / name)),
                "配置已由其他人修改，请先核对 " + name,
            )
        # An interrupted remove may already have restored the original file.
        account = Path("/etc") / ACCOUNT
        saved = ctx.data / "installed-account"
        expected = ctx.state["files"][ACCOUNT]
        if digest(account) == expected:
            write(saved, account.read_text())
        require(expected and digest(saved) == expected, "PAM 备份不符")
        system("disable", "--now", *units, "sssd", "cube-external", "cube-cloudflared")
        for name in ETC:
            if name == AUTH_STACK and name not in ctx.state["files"]:
                continue
            f = Path("/etc") / name
            old = ctx.data / "before" / name
            if old.exists():
                shutil.copy2(old, f)
            else:
                f.unlink(missing_ok=True)
        auth = Path("/root/.ssh/authorized_keys")
        if auth.is_file() and not auth.is_symlink():
            write(
                auth,
                "".join(
                    l
                    for l in auth.read_text().splitlines(True)
                    if not (
                        l.startswith("restrict,from=")
                        and 'command="/usr/local/sbin/cube-links-node"' in l
                    )
                ),
            )
        sp.run(["sshd", "-t"], check=True)
        sp.run(["visudo", "-c"], check=True)
        system("reload", "ssh")
        require(api(ctx, "removed")["ok"], "回执未确认")


def collect(ctx):
    local_check(ctx)
    response = api(ctx, "collectors")
    sources = response["collectors"]
    active = ctx.state.get("collector_units", [])
    wanted = []
    for item in sources:
        key = canonical(item["instance"])
        wanted.extend([f"cube-stream-{key}.service", f"cube-collect-{key}.service"])
    for unit in set(active) - set(wanted):
        system("disable", "--now", unit)
        (UNITS / unit).unlink(missing_ok=True)
        active.remove(unit)
        ctx.save()
    if sources:
        src = ctx.source("Usage")
        venv = ctx.runtime / "venv"
        sp.run(["python3", "-m", "venv", venv], check=True)
        cmd = [
            venv / "bin/pip",
            "install",
            "-c",
            src / "requirements-constraints.txt",
            "-r",
            src / "requirements-collector.txt",
        ]
        wheels = ctx.runtime / "wheels"
        if wheels.exists():
            sp.run(
                ["python3", src / "deploy/wheelhouse.py", "verify", wheels], check=True
            )
            cmd += ["--no-index", "--find-links", wheels]
        sp.run(cmd, check=True)
    for idx, item in enumerate(sources):
        key = item["instance"]
        d = ctx.data / key
        d.mkdir(exist_ok=True)
        require(d.resolve() == d, "采集目录异常")
        host = item["host"]
        pin = item["host_key"]
        port = int(item["port"])
        db = int(item["db_port"])
        user = item["user"]
        require(
            re.fullmatch("[a-z0-9][a-z0-9.-]*", host)
            and re.fullmatch("[a-z][a-z0-9]{0,30}", user)
            and re.fullmatch("ssh-ed25519 [a-zA-Z0-9+/]{68}", pin)
            and 0 < port < 65536
            and 0 < db < 65536,
            "台账转发配置无效",
        )
        write(
            d / "known_hosts",
            (host if port == 22 else f"[{host}]:{port}") + " " + pin + "\n",
        )
        write(d / "password", item["collector"])
        cfg = d / "collector.toml"
        if not cfg.exists():
            write(
                cfg,
                (src / "deploy/collector.toml")
                .read_text()
                .replace("discover_active_uids = false", "discover_active_uids = true"),
            )
        for name in ("state", "state/live"):
            (d / name).mkdir(exist_ok=True)
        stream, collector = wanted[idx * 2 : idx * 2 + 2]
        for unit in (stream, collector):
            require(not (UNITS / unit).exists() or unit in active, "已存在其他采集服务")
        portfile = d / "port"
        if not portfile.exists():
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                write(portfile, str(s.getsockname()[1]))
        local = int(portfile.read_text())
        forward = (BASE / "cube-compute/join/forward.service").read_text()
        forward = (
            forward.replace("/var/lib/adm-accounting", str(d / "state"))
            .replace("/etc/adm-accounting/stream", str(BASE / "stream"))
            .replace("/etc/adm-accounting/hosts", str(d / "known_hosts"))
        )
        forward = re.sub(
            r"/usr/bin/ssh .*? -o BatchMode=yes",
            f"/usr/bin/ssh -F /dev/null -o IdentitiesOnly=yes -o GlobalKnownHostsFile=/dev/null -p {port} -o BatchMode=yes",
            forward,
        )
        forward, count = re.subn(
            r"-L 127.0.0.1:\d+:127.0.0.1:\d+ CUSER@[^']+",
            f"-L 127.0.0.1:{local}:127.0.0.1:{db} {user}@{host}",
            forward,
        )
        require(count == 1, "转发模板版本不匹配")
        env = dict(
            ADM_NODE_ID=response["id"],
            ADM_COMPUTE_POLICY="1",
            ADM_NODE_UUID=ctx.instance,
            ADM_DB_PORT=local,
            ADM_COLLECTOR_CONFIG=cfg,
            ADM_STATE=d / "state",
            ADM_SECRET_FILE=d / "password",
        )
        write(d / "env", "".join(f"{k}={v}\n" for k, v in env.items()))
        code = d / "current"
        shutil.copytree(
            src / "adm_accounting", code / "adm_accounting", dirs_exist_ok=True
        )
        service = (
            (src / "deploy/systemd/accounting-collector.service")
            .read_text()
            .replace("/etc/adm-accounting/collector.toml", str(cfg))
            .replace("/etc/adm-accounting/collector.env", str(d / "env"))
            .replace("/opt/adm-accounting/current/.venv", str(venv))
            .replace("/opt/adm-accounting/current", str(code))
            .replace("/var/lib/adm-accounting", str(d / "state"))
        )
        for name, content in ((stream, forward), (collector, service)):
            write(UNITS / name, content)
            (UNITS / name).chmod(0o644)
            if name not in active:
                active.append(name)
        ctx.state["collector_units"] = active
        ctx.save()
        system("daemon-reload")
        system("enable", stream, collector)
        system("restart", stream, collector)
        for unit in (stream, collector):
            system("is-active", "--quiet", unit)
    print("已同步台账数量", len(sources))
