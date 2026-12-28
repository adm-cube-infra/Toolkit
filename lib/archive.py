"""One trusted offline archive per instance. SHA-256 detects corruption, not authorship."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import subprocess
import tarfile
import tempfile
import time

import distribution
import release


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def create(ctx):
    dest = ctx.root / "backups"
    require(not dest.is_symlink(), "备份目录异常")
    dest.mkdir(mode=0o700, exist_ok=True)
    dest.chmod(0o700)
    require(ctx.config == ctx.state["installed_config"], "请按运行配置备份")
    require(ctx.state["distribution"] == distribution.identity(ctx.root),
            "请切换到上次成功部署的版本再备份")
    extra = getattr(ctx.module, "backup_paths", lambda _: [])(ctx)
    system = []
    for p in sorted(set(extra), key=lambda p: len(p.parts)):
        require(p.is_absolute() and p != Path("/") and ".." not in p.parts, "非法系统路径")
        if not os.path.lexists(p) or p.is_relative_to(ctx.data) or any(p.is_relative_to(x) for x in system):
            continue
        require(not ctx.root.is_relative_to(p), "备份范围不能包含 Toolkit 根目录")
        system.append(p)
    metadata = getattr(ctx.module, "backup_metadata", lambda _: {})(ctx)
    manifest = dict(format=1, instance=ctx.instance, kind=ctx.kind, root=str(ctx.root),
                    machine=platform.machine(), distribution=ctx.state["distribution"],
                    system=[str(p) for p in system], metadata=metadata, timestamp=time.time_ns())
    # Snapshot the installed configuration, never a staged upgrade or a registration token.
    import yaml
    with tempfile.TemporaryDirectory(dir=dest) as td:
        stage = Path(td)
        (stage / "manifest.json").write_text(json.dumps(manifest))
        (stage / "config.yaml").write_text(yaml.safe_dump(ctx.config, allow_unicode=True))
        temp = stage / "snapshot.tar"
        subprocess.run(["tar", "--acls", "--xattrs", "--numeric-owner", "--hard-dereference",
                        "-cf", temp, "-C", stage, "manifest.json", "config.yaml",
                        "-C", ctx.root, "data", "runtime/state.json", "-C", "/",
                        *(str(p.relative_to("/")) for p in system)], check=True)
        temp.chmod(0o600)
        validate(temp)
        with temp.open("rb") as f:
            os.fsync(f.fileno())
        path = dest / f"{ctx.instance}-{manifest['timestamp']}-{digest(temp)}.tar"
        temp.rename(path)
        print("冷备份", path)


def validate(path):
    """Reject duplicate entries, path traversal, devices and writes through symlinks."""
    names = set()
    links = set()
    directories = set()
    try:
        with tarfile.open(path, mode="r:") as tar:
            for entry in tar:
                key = PurePosixPath(entry.name)
                require(key.parts and not key.is_absolute() and ".." not in key.parts
                        and str(key) == entry.name and key not in names, "归档路径异常或重复")
                require(entry.isfile() or entry.isdir() or entry.issym(), "归档含特殊文件")
                names.add(key)
                if entry.issym():
                    links.add(key)
                directories.update(key.parents)
                if entry.name in ("manifest.json", "config.yaml", "runtime/state.json", "data/.owner"):
                    require(entry.isfile(), "归档关键文件不能是链接")
    except tarfile.TarError as err:
        raise ValueError("归档格式异常") from err
    require(not links.intersection(directories), "归档经过软链接写入")
    require(all(PurePosixPath(x) in names for x in (
        "manifest.json", "config.yaml", "runtime/state.json", "data/.owner")), "归档缺少恢复材料")


def restore(root, context, stamp, args):
    parser = argparse.ArgumentParser(prog="bin/restore")
    parser.add_argument("--check", action="store_true", help="仅校验归档与目标主机")
    parser.add_argument("archive", type=Path)
    opts = parser.parse_args(args)
    path = opts.archive
    match = re.search(r"-([0-9a-f]{64})[.]tar$", path.name)
    require(match and path.is_file() and not path.is_symlink() and digest(path) == match[1],
            "备份校验失败，请保留完整文件名并核对来源")
    validate(path)
    runtime = root / "runtime"
    require(not runtime.is_symlink() and not any(os.path.lexists(p) for p in (
        root / "data", root / "config.yaml", runtime / "state.json", runtime / "restore.pending")),
        "请使用无配置、无数据、无部署记录的新 Toolkit")
    with tempfile.TemporaryDirectory(dir=root, prefix=".cube-restore-") as td:
        tree = Path(td)
        subprocess.run(["tar", "--acls", "--xattrs", "--numeric-owner", "--same-owner",
                        "--same-permissions", "-xf", path, "-C", tree], check=True)
        manifest = json.loads((tree / "manifest.json").read_text())
        require(manifest["format"] == 1 and manifest["machine"] == platform.machine()
                and manifest["distribution"] == distribution.identity(root), "架构、版本或锁文件不一致")
        ctx = context("restore", restore_from=tree)
        state = ctx.state
        old = Path(manifest["root"])
        require(old.is_absolute() and ".." not in old.parts and old != Path("/"), "原安装目录无效")
        require(state["identity"] == dict(ctx.identity, root=str(old))
                and state["status"] in ("running", "stopped")
                and manifest["instance"] == ctx.instance and manifest["kind"] == ctx.kind
                and state["distribution"] == manifest["distribution"]
                and state["owner"] == (tree / "data/.owner").read_text()
                and ctx.config == state["installed_config"] and not ctx.config.get("token"),
                "实例身份、配置或归属不一致")
        ctx.target = release.target(ctx)
        require(state["applied"] == ctx.target, "请使用原部署代码、配置与外部凭据")
        ctx.restore_metadata = manifest["metadata"]
        ctx.restore_data = tree / "data"
        for name in manifest["system"]:
            p = Path(name)
            require(p.is_absolute() and ".." not in p.parts and os.path.lexists(tree / p.relative_to("/")),
                    "系统材料不完整")
        if hasattr(ctx.module, "restore_check"):
            ctx.module.restore_check(ctx, old, tree)
        print("备份核对通过", ctx.kind, ctx.instance, old, "→", root, flush=True)
        if opts.check:
            return
        require(input("确认原实例已离线，输入完整 UUID 恢复：").strip() == ctx.instance, "已取消")
        runtime.mkdir(mode=0o700, exist_ok=True)
        marker = runtime / "restore.pending"
        marker.write_text(ctx.instance)
        # Failure leaves the partially rebuilt instance fenced. Never retry over live data.
        ctx.restore_data.rename(ctx.data)
        ctx.file = root / "config.yaml"
        (tree / "config.yaml").rename(ctx.file)
        ctx.record = runtime / "state.json"
        state.update(identity=ctx.identity, directory=stamp(ctx.data), status="stopped")
        ctx.module.restore(ctx, old, tree)
        ctx.verify()
        ctx.save()
        marker.unlink()
        print("已恢复，实例保持停止。核对后执行 bin/up")
