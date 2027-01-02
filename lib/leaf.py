"""Native Ayakaleaf Toolkit checkout and Cube-owned integration files."""
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

REPO = "Ayakaleaf-toolkit"
FOLDER = "ayakaleaf-toolkit"
DIRS = ("mongo", "mongo-config", "git-bridge", "redis", "overleaf")


def root(ctx):
    return ctx.data / FOLDER


def active(ctx):
    return ctx.kind == "overleaf" and ctx.state.get("web", {}).get("nested_leaf")


def command(ctx, *args):
    op, *flags = args
    if op not in ("start", "stop", "logs", "up") or (op == "up" and "sharelatex" not in flags):
        op, flags = "docker-compose", list(args)
    return [root(ctx) / "bin" / op, *flags]


def managed(ctx):
    folder = root(ctx)
    for sub in ("bin", "lib"):
        for path in sorted((folder / sub).rglob("*")):
            if path.is_file():
                yield path
    for filename in ("overleaf.rc", "version", "docker-compose.override.yml"):
        yield folder / "config" / filename


def install(ctx, put, run):
    folder = root(ctx)
    src = ctx.source(REPO)
    cfg = folder / "config"
    for sub in ("bin", "lib", "doc", "LICENSE", "README.md", "Deploy.md"):
        item = src / sub
        files = item.rglob("*") if item.is_dir() else [item]
        for file in files:
            if file.is_file():
                dst = folder / file.relative_to(src)
                if file.resolve() != file or dst.resolve() != dst or (dst.exists() and dst.stat().st_nlink != 1):
                    raise ValueError("内层 Toolkit 路径含链接")
                dst.parent.mkdir(parents=True, exist_ok=True)
                if not dst.exists() or dst.read_bytes() != file.read_bytes():
                    shutil.copyfile(file, dst)
                dst.chmod(0o755 if file.stat().st_mode & 0o111 else 0o644)
    if cfg.resolve() != cfg or (cfg / "variables.env").is_symlink():
        raise ValueError("内层配置路径含链接")
    cfg.mkdir(mode=0o700, exist_ok=True)
    if not (cfg / "variables.env").exists():
        run(folder / "bin/init", cwd=folder)
        # Authentication and secrets are supplied by the managed Compose overlay.
        env = cfg / "variables.env"
        put(env, "".join(line for line in env.read_text().splitlines(True)
                         if not line.startswith(("OVERLEAF_INVITE_TOKEN_SECRET=", "EXTERNAL_AUTH=",
                                                 "EMAIL_CONFIRMATION_DISABLED=", "OVERLEAF_CONFIG_SERVER_PRO="))))
    if (cfg / "variables.env").stat().st_nlink != 1:
        raise ValueError("内层配置含硬链接")
    (cfg / "variables.env").chmod(0o600)
    put(cfg / "version", (src / "lib/config-seed/version").read_text())
    port = ctx.state["web"]["ports"]["port"]
    sandbox = ctx.config.get("sandboxed_compiles", False)
    if type(sandbox) is not bool:
        raise ValueError("sandboxed_compiles 必须为布尔值")
    refs = ctx.state.get("standalone_images", {"mongo": "mongo:8.0", "redis": "redis:7.4"})
    mongo_image, mongo_tag = refs["mongo"].split("@")[0].rsplit(":", 1)
    # The outer launcher owns replica-set initialization and image pinning.
    put(cfg / "overleaf.rc", f"""PROJECT_NAME=cube-{ctx.instance}
SERVER_PRO=true
OVERLEAF_LISTEN_IP=127.0.0.1
OVERLEAF_PORT={port}
OVERLEAF_DATA_PATH=data/overleaf
MONGO_ENABLED=false
MONGO_IMAGE={mongo_image}
MONGO_VERSION={mongo_tag}
MONGO_DATA_PATH=data/mongo
REDIS_ENABLED=true
REDIS_IMAGE={refs["redis"]}
REDIS_AOF_PERSISTENCE={str(not ctx.state["web"].get("legacy_rdb")).lower()}
REDIS_DATA_PATH=data/redis
GIT_BRIDGE_ENABLED=true
GIT_BRIDGE_DATA_PATH=data/git-bridge
NGINX_ENABLED=false
SIBLING_CONTAINERS_ENABLED={str(sandbox).lower()}
SIBLING_CONTAINERS_PULL=false
DOCKER_SOCKET_PATH=/run/docker.sock
""")
    ctx.state["web"]["nested_leaf"] = True


def logo(data, toolkit):
    """Read only a single PNG, never a symlink or a directory of configuration."""
    path = data / FOLDER / "config/logo.png"
    if path.is_symlink() or path.resolve() != path:
        raise ValueError("Logo 路径含链接")
    if not path.exists():
        path = toolkit / "templates/overleaf/logo.png"
    if not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("Logo 需要不超过 4 MiB 的 PNG 文件")
    image = path.read_bytes()
    if not image.startswith(b"\x89PNG\r\n\x1a\n") or image[12:16] != b"IHDR" or image[-8:-4] != b"IEND":
        raise ValueError("Logo 格式无效")
    return image


def db_images(cfg):
    """Read literal image references without evaluating a legacy shell script."""
    rc = {}
    fields = {"MONGO_IMAGE", "MONGO_VERSION", "REDIS_IMAGE", "SIBLING_CONTAINERS_ENABLED",
              "MONGO_ENABLED", "REDIS_ENABLED", "GIT_BRIDGE_ENABLED", "REDIS_AOF_PERSISTENCE",
              "OVERLEAF_DATA_PATH", "MONGO_DATA_PATH", "REDIS_DATA_PATH", "GIT_BRIDGE_DATA_PATH"}
    for line in (cfg / "overleaf.rc").read_text().splitlines():
        name, sep, value = line.strip().removeprefix("export ").partition("=")
        name = name.strip()
        if not sep or name not in fields:
            continue
        values = shlex.split(value, comments=True)
        if len(values) > 1 or name in rc:
            raise ValueError("旧站配置值不明确 " + name)
        rc[name] = values[0] if values else ""
    repo = rc.get("MONGO_IMAGE", "mongo")
    tag = rc.get("MONGO_VERSION")
    if not tag and re.fullmatch(r"mongo:[0-9]+[.].+", repo):
        repo, tag = repo.split(":", 1)
    redis = rc.get("REDIS_IMAGE", "")
    # These fields are also rendered into a shell configuration file.
    image_path = r"(?:(?:[a-z0-9][a-z0-9.-]*)(?::[0-9]+)?/)?[a-z0-9]+(?:[._/-]+[a-z0-9]+)*"
    digest = r"@sha256:[0-9a-f]{64}"
    if not re.fullmatch(image_path, repo):
        raise ValueError("MONGO_IMAGE 需填写镜像仓库名")
    if not tag or not re.fullmatch(r"[0-9]+[.][a-zA-Z0-9_.-]+(?:" + digest + ")?", tag):
        raise ValueError("MONGO_VERSION 需填写带主次版本的镜像标签")
    if not re.fullmatch(image_path + r"(?::[a-zA-Z0-9_][a-zA-Z0-9_.-]*)?(?:" + digest + ")?", redis):
        raise ValueError("REDIS_IMAGE 需填写镜像引用")
    return rc, {"mongo": repo + ":" + tag, "redis": redis}


def standalone(folder, config, *, live=False):
    """Recognise only a cold copy of the supported native standalone layout."""
    cfg, data = folder / "config", folder / "data"

    def check(ok, reason):
        if not ok:
            raise ValueError("不能接管独立站副本：" + reason)

    check(data.is_dir() and data.resolve() == data, str(data))
    names = {p.name for p in data.iterdir()}
    if (data / ".gitkeep").is_file() and not (data / ".gitkeep").is_symlink():
        names.discard(".gitkeep")
    check(names == set(DIRS) - {"mongo-config"}, "目录不完整或存在额外内容 " + str(data))
    for path in (cfg, *(data / d for d in DIRS if d != "mongo-config")):
        check(path.resolve() == path and path.is_dir(), str(path))
    check({p.name for p in cfg.iterdir()} <=
          {"variables.env", "version", "overleaf.rc", ".gitkeep", "logo.png"}, "请只复制站点配置和 Logo")
    for p in cfg.iterdir():
        check(p.is_file() and not p.is_symlink() and p.stat().st_nlink == 1, str(p))
    check((cfg / "version").read_text().strip() == "6.3.4", "仅支持 6.3.4")
    rc, _ = db_images(cfg)
    for k, v in dict(MONGO_ENABLED="true", REDIS_ENABLED="true",
                     REDIS_AOF_PERSISTENCE="true", GIT_BRIDGE_ENABLED="true",
                     OVERLEAF_DATA_PATH="data/overleaf", MONGO_DATA_PATH="data/mongo",
                     REDIS_DATA_PATH="data/redis", GIT_BRIDGE_DATA_PATH="data/git-bridge").items():
        check(rc.get(k) == v, k)
    check((rc.get("SIBLING_CONTAINERS_ENABLED") == "true") == config.get("sandboxed_compiles", False),
          "请核对 config.yaml 的 sandboxed_compiles 与原站一致")
    for p in (data / "mongo/WiredTiger", data / "mongo/WiredTiger.wt",
              data / "redis/appendonlydir/appendonly.aof.manifest"):
        check(p.resolve() == p and p.is_file() and p.stat().st_size, str(p))
    check((data / "overleaf/data").is_dir() and not (data / "overleaf/data").is_symlink(), "缺少工程数据")
    env = (cfg / "variables.env").read_text()
    invite = [s.split("=", 1)[1].strip().strip("'\"") for s in env.splitlines()
              if s.startswith("OVERLEAF_INVITE_TOKEN_SECRET=")]
    check(len(invite) == 1 and invite[0], "缺少原邀请密钥或存在重复定义")
    check(not any(s.startswith(("CUBE_", "OVERLEAF_MONGO_URL=", "MONGO_URL="))
                  for s in env.splitlines()), "存在托管配置或外部数据库")
    lock = data / "mongo/mongod.lock"
    if live:
        return
    check(not lock.is_symlink() and lock.is_file() and not lock.stat().st_size, "MongoDB 未正常停机")
    manifest = data / "redis/appendonlydir/appendonly.aof.manifest"
    for line in manifest.read_text().splitlines():
        parts = line.split()
        check(len(parts) >= 2 and parts[0] == "file" and Path(parts[1]).name == parts[1]
              and (manifest.parent / parts[1]).is_file(), "Redis AOF 不完整")
    return [folder, data, *(data / d for d in DIRS if d != "mongo-config")]


def idle_compile(ctx, row):
    """CLSI keeps stopped per-project containers for reuse after a compile."""
    match = re.fullmatch(r"/project-([0-9a-f]{24}(?:-[0-9a-f]{24})?)-[0-9a-f]{32}", row["Name"])
    if not match or ctx.kind != "overleaf" or not ctx.config.get("sandboxed_compiles"):
        return False
    state = row.get("State", {})
    if state.get("Status") != "exited" or state.get("Running") is not False:
        return False
    if row.get("HostConfig", {}).get("RestartPolicy", {}).get("Name") != "no":
        return False
    if len(row["Mounts"]) != 1:
        return False
    mount = row["Mounts"][0]
    source = root(ctx) / "data/overleaf/data/compiles" / match[1]
    return (mount.get("Type") == "bind" and mount.get("Destination") == "/compile"
            and mount.get("Source") == str(source) and source.resolve() == source)


def offline(source):
    if not shutil.which("docker"):
        if Path("/run/docker.sock").exists():
            raise ValueError("检测到 Docker 套接字，需安装 docker 命令以确认旧站停机")
        return
    ids = subprocess.check_output(["docker", "ps", "-q", "--no-trunc"], text=True).split()
    if not ids:
        return
    for container in json.loads(subprocess.check_output(["docker", "inspect", *ids])):
        for mount in container["Mounts"]:
            if not mount.get("Source"):
                continue
            path = Path(mount["Source"]).resolve()
            if path.is_relative_to(source) or source.is_relative_to(path):
                raise ValueError("请先停止使用旧目录的容器 " + container["Name"])


def fingerprint(folder):
    result = {}
    for part in ("config", "data"):
        for directory, dirs, files in os.walk(folder / part, onerror=raise_walk_error):
            for item in ["", *dirs, *files]:
                path = Path(directory) / item
                if path.is_symlink() or not (path.is_file() or path.is_dir()):
                    raise ValueError("迁移目录含链接或特殊文件 " + str(path))
                st = path.stat()
                digest = None
                if path.is_file():
                    with path.open("rb") as stream:
                        digest = hashlib.file_digest(stream, "sha256").digest()
                result[path.relative_to(folder)] = (st.st_mode, st.st_uid, st.st_gid, digest)
    return result


def raise_walk_error(error):
    raise error


def migration_digest(files):
    h = hashlib.sha256()
    for path, (mode, uid, gid, digest) in sorted(files.items()):
        h.update(json.dumps([str(path), mode, uid, gid, digest.hex() if digest else None]).encode())
    return h.hexdigest()


def migrate(ctx, source, *, check=False):
    if source.is_relative_to(ctx.root) or ctx.root.is_relative_to(source):
        raise ValueError("新旧 Toolkit 目录不可重叠")
    if not check:
        offline(source)
    standalone(source, ctx.config, live=check)
    _, refs = db_images(source / "config")
    print("沿用旧站镜像", refs["mongo"], refs["redis"])
    if check:
        size = sum(p.stat().st_size for d in ("config", "data") for p in (source / d).rglob("*")
                   if p.is_file() and not p.is_symlink())
        free = shutil.disk_usage(ctx.root).free
        print("预计复制字节", size, "目标可用字节", free)
        if free < size:
            raise ValueError("空间不足，请额外预留镜像与数据库运行空间")
        print("配置预检通过。未检查旧站运行状态、镜像可用性或数据兼容性。")
        return
    print("正在核对旧站配置、数据库和工程文件，目标实例", ctx.instance, flush=True)
    expected = fingerprint(source)
    if ctx.data.exists():
        journal = ctx.pending_migration()
        if (migration_digest(expected) != journal["fingerprint"]
                or {p.name for p in ctx.data.iterdir()} != {FOLDER, ".owner"}
                or {p.name for p in root(ctx).iterdir()} != {"config", "data"}
                or fingerprint(root(ctx)) != expected):
            raise ValueError("源站或落地副本已变化，请保留现场并使用空白新目录")
        offline(source)
        ctx.verify()
        ctx.state = journal["state"]
        ctx.save()
        print("已核验并完成中断的迁移。请执行 bin/up。")
        return
    with tempfile.TemporaryDirectory(dir=ctx.runtime, prefix="migrate-") as temp:
        staged = Path(temp) / "data"
        target = staged / FOLDER
        target.mkdir(parents=True, mode=0o700)
        subprocess.run(["cp", "-a", "--reflink=auto", "--", source / "config", source / "data", target],
                       check=True)
        if fingerprint(target) != expected or fingerprint(source) != expected:
            raise ValueError("旧站已变化或副本不完整，未接管")
        offline(source)
        logo(staged, ctx.root)
        ctx.verify()
        if ctx.original != yaml.safe_load(ctx.file.read_text()):
            raise ValueError("迁移过程中 config.yaml 发生变化")
        ctx.register(staged, migration_digest(expected))
    print("已核对并复制旧站。保持旧站离线，确认域名和 Nginx 后运行 bin/up。")
