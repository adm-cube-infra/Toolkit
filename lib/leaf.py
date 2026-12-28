"""Native Ayakaleaf Toolkit checkout and Cube-owned integration files."""
import shutil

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
    # Mongo is provided by our authenticated replica-set overlay. Do not let
    # bin/up run the standalone unauthenticated rs.initiate() against it.
    put(cfg / "overleaf.rc", f"""PROJECT_NAME=cube-{ctx.instance}
SERVER_PRO=true
OVERLEAF_LISTEN_IP=127.0.0.1
OVERLEAF_PORT={port}
OVERLEAF_DATA_PATH=data/overleaf
MONGO_ENABLED=false
MONGO_IMAGE=mongo
MONGO_VERSION=8.0
MONGO_DATA_PATH=data/mongo
REDIS_ENABLED=true
REDIS_AOF_PERSISTENCE={str(not ctx.state["web"].get("legacy_rdb")).lower()}
REDIS_DATA_PATH=data/redis
GIT_BRIDGE_ENABLED=true
GIT_BRIDGE_DATA_PATH=data/git-bridge
NGINX_ENABLED=false
SIBLING_CONTAINERS_ENABLED={str(sandbox).lower()}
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
