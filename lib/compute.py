"""Run the Portal-rendered Compute installer locally. Never store a join token in argv."""

import hashlib
import json
import re
import shutil
import socket
import subprocess as sp
import urllib.request
from pathlib import Path

from main import canonical, require, write

BASE = Path("/root/lab/pre-cache")
UNITS = Path("/etc/systemd/system")
NODE = Path("/etc/cube-node-uuid")
FIXED = [
    "cube-agent.service",
    "cube-sessions.timer",
    "cube-links-recover.timer",
    "cube-addresses.timer",
]
ETC = [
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


def check(ctx):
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


def prepare(ctx):
    if ctx.state["status"] in ("running", "stopped") and ctx.action != "upgrade":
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
    url = ctx.config["portal"].rstrip("/") + "/join/install.py"
    with urllib.request.urlopen(url, timeout=30) as resp:
        raw = resp.read()
    require(
        hashlib.sha256(raw).hexdigest() == ctx.config["installer_sha256"],
        "安装器摘要不符，请核对门户版本",
    )
    write(ctx.data / "install.py", raw.decode())


def api(ctx, op):
    host = " ".join(Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text().split()[:2])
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
    with urllib.request.urlopen(req, timeout=30) as resp:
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
    if ctx.state["status"] in ("running", "stopped") and ctx.action != "upgrade":
        api(ctx, "identity")
        lifecycle(ctx, "start")
        return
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
    if ctx.action == "upgrade":
        require(api(ctx, "identity")["instance"] == ctx.instance, "请先在门户下发更新")
    sp.run(cmd, input=token + "\n", text=True, start_new_session=True, check=True)
    require(NODE.read_text().strip() == ctx.instance, "节点安装未完成")
    ctx.state.pop("attempt", None)
    ctx.state.pop("previous_client", None)
    ctx.state["files"] = {name: digest(Path("/etc") / name) for name in ETC}
    ctx.save()


def backup_paths(ctx):
    return [
        BASE,
        NODE,
        Path("/var/lib/cube-bindings"),
        Path("/etc/cube-push"),
        Path("/etc/cube-telemetry"),
    ]


def system(*args):
    sp.run(["systemctl", *args], check=True)


def lifecycle(ctx, action):
    check(ctx)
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
    check(ctx)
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
        venv = ctx.data / "venv"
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
        system("is-active", stream, collector)
    print("已同步台账数量", len(sources))
