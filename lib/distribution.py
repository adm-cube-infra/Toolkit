"""Read a Cube release or select a signed Toolkit tag without starting services."""
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
NUMBER = r"(0|[1-9][0-9]*)"
TAG = re.compile(rf"v{NUMBER}\.{NUMBER}\.{NUMBER}(?:-rc\.([1-9][0-9]*))?")


def order(tag):
    match = TAG.fullmatch(tag)
    if not match:
        raise ValueError("版本格式应为 v1.2.3 或 v1.2.3-rc.1")
    major, minor, patch, rc = match.groups()
    return int(major), int(minor), int(patch), rc is None, int(rc or 0)


def candidate(tags, wanted):
    if wanted in ("latest", "stable"):
        matches = [t for t in tags if TAG.fullmatch(t) and (wanted == "latest" or "-" not in t)]
        if not matches:
            raise ValueError("没有符合条件的发行版")
        return max(matches, key=order)
    order(wanted)
    if wanted not in tags:
        raise ValueError("远端不存在该版本")
    return wanted


def identity(root):
    version = (root / "version").read_text().strip()
    order(version)
    lock = hashlib.sha256()
    for name in ("versions.lock", "images.lock", "database.lock"):
        lock.update((root / name).read_bytes() + b"\0")
    return {"version": version, "lock": lock.hexdigest()}


def describe(info):
    return info["version"] + "  锁文件 " + info["lock"][:12] if info else "未记录"


def report(root):
    print("当前目标", describe(identity(root)))
    state = root / "runtime/state.json"
    if state.exists():
        data = json.loads(state.read_text())
        print("上次成功应用", describe(data.get("distribution")))
        print("实例状态", data["status"])
    else:
        print("当前目录尚未部署实例")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def verify(raw, tag, public):
    header, sep, sig = raw.partition(b"-----BEGIN PGP SIGNATURE-----")
    lines = header.split(b"\n\n", 1)[0].splitlines()
    if not sep or lines[1:3] != [b"type commit", b"tag " + tag.encode()]:
        raise ValueError("发行标签名称、类型或签名缺失")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        payload = b"".join(line for line in public.splitlines() if line and
                            not line.startswith((b"-", b"=")) and b":" not in line)
        (path / "trusted.gpg").write_bytes(base64.b64decode(payload, validate=True))
        (path / "tag.asc").write_bytes(sep + sig)
        subprocess.run(["gpgv", "--homedir", tmp, "--keyring", str(path / "trusted.gpg"),
                        str(path / "tag.asc"), "-"], input=header, check=True)


def select(wanted):
    if Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve() != ROOT:
        raise ValueError("请在独立的 Toolkit Git 目录执行")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("请先处理受 Git 跟踪的本地修改")
    tags = {}
    for line in git("ls-remote", "--refs", "--tags", "origin", "refs/tags/v*").decode().splitlines():
        sha, name = line.split()
        tags[name.removeprefix("refs/tags/")] = sha
    tag = candidate(tags, wanted)
    ref = "refs/tags/" + tag
    git("fetch", "--no-tags", "origin", ref + ":" + ref)
    oid = tags[tag]
    if git("rev-parse", ref).decode().strip() != oid:
        raise ValueError("远端标签发生变化，请核对发行记录")
    verify(git("cat-file", "tag", oid), tag, (ROOT / "release-key.asc").read_bytes())
    commit = git("rev-parse", oid + "^{commit}").decode().strip()
    if git("show", commit + ":version").decode().strip() != tag:
        raise ValueError("标签与版本文件不一致")
    for name in ("versions.lock", "images.lock", "database.lock"):
        if not git("show", commit + ":" + name).strip():
            raise ValueError("目标缺少版本锁")
    state = ROOT / "runtime/state.json"
    if state.exists():
        applied = json.loads(state.read_text()).get("distribution")
        if applied and order(tag) < order(applied["version"]):
            raise ValueError("在役实例不支持直接降级，请按恢复指南处理")
    git("checkout", "--no-overwrite-ignore", "--detach", commit)
    report(ROOT)
    print("已切换部署文件。请运行 bin/plan，核对后运行 bin/up")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["version"]:
            report(ROOT)
        elif len(sys.argv) == 3 and sys.argv[1] == "select":
            os.umask(0o077)
            if os.getuid() != 0:
                sys.exit("请用 root 选择部署版本")
            with open("/run/cube-toolkit.lock", "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                select(sys.argv[2])
        else:
            sys.exit("用法 bin/version 或 bin/select-version latest|stable|vX.Y.Z")
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
