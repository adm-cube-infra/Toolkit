"""Release selection is per instance. Never use an unrelated application's pin."""
import hashlib
import leaf
import json
import re
from pathlib import Path

SOURCES = {
    "management": ("Portal", "Compute", "SSO", "BMC"),
    "compute": ("Compute", "Portal"),
    "ai": ("Portal", "AI"),
    "usage": ("Portal", "Usage"),
    "overleaf": ("Portal", "Ayakaleaf"),
}
IMAGES = {"ai": ("ai",), "usage": ("usage",), "overleaf": ("ayakaleaf", "git-bridge")}


def pins(root):
    result = {}
    for line in (root / "versions.lock").read_text().splitlines():
        name, _, sha = line.split()
        if name in result or not re.fullmatch("[0-9a-f]{40}", sha):
            raise ValueError("组件版本锁无效")
        result[name] = sha
    return result


def config(ctx):
    return {k: v for k, v in ctx.config.items() if k not in ("token", "client_cache", "bootstrap")}


def target(ctx):
    kind = ctx.kind
    cfg = config(ctx)
    active = list(SOURCES[kind])
    if kind == "management" and not cfg["bmc"]["enabled"]:
        active.remove("BMC")
    if kind in ("ai", "overleaf") and not cfg.get("build"):
        active = ["Portal"]
    if kind == "overleaf":
        active.append(leaf.REPO)
    refs = pins(ctx.root)
    files = {}
    for section in (() if kind == "compute" else ("smtp", "cloudflare")):
        for key, path in (cfg.get(section) or {}).items():
            if path and key.endswith("_file"):
                files[section + "." + key] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    digest = hashlib.sha256()
    folders = [ctx.root / "lib" / ("web.py" if kind in IMAGES else kind + ".py")]
    folders.append(ctx.root / "lib/host_identity.py")
    if kind == "management" or kind in IMAGES:
        folders.append(ctx.root / "lib/container_logs.py")
    if kind != "compute":
        folders.append(ctx.root / "lib/db_images.py")
        import db_images
        for key in {"management": ("postgres",), "ai": ("mysql",), "usage": ("mysql",),
                    "overleaf": ("mongo", "redis")}.get(kind, ()):
            if key not in ctx.state.get("standalone_images", {}):
                digest.update(db_images.image(ctx, key).encode() + b"\0")
    if kind == "management":
        folders.append(ctx.root / "lib/management_pg.py")
        folders += [ctx.root / "lib/management_update.py", ctx.root / "lib/management_recovery.py", ctx.root / "lib/migrate.py", ctx.root / "templates/management",
                    ctx.root / "migrations/portal"]
    elif kind in IMAGES:
        folders.append(ctx.root / "templates/web")
    if kind == "overleaf":
        folders.extend((ctx.root / "lib/leaf.py", ctx.root / "templates/overleaf/proxy.inc"))
        files["logo.png"] = hashlib.sha256(leaf.logo(ctx.file.parent / "data", ctx.root)).hexdigest()
        env = ctx.file.parent / "data" / leaf.FOLDER / "config/variables.env"
        if env.resolve() != env:
            raise ValueError("内层配置路径含链接")
        if env.exists():
            files["variables.env"] = hashlib.sha256(env.read_bytes()).hexdigest()
    for folder in folders:
        for path in sorted(folder.rglob("*")) if folder.is_dir() else [folder]:
            if path.is_file() and "__pycache__" not in path.parts:
                digest.update(str(path.relative_to(ctx.root)).encode() + b"\0")
                digest.update(hashlib.sha256(path.read_bytes()).digest())
    return dict(versions={n: refs[n] for n in active}, toolkit=digest.hexdigest(),
                config=hashlib.sha256(json.dumps(cfg,sort_keys=True).encode()).hexdigest(),
                images={k:ctx.images[k] for k in IMAGES.get(kind, ()) if not cfg.get("build")},
                revisions={k:ctx.revisions[k] for k in IMAGES.get(kind, ()) if not cfg.get("build")},
                files=files)


def describe(ctx, previous):
    if ctx.state.get("status") not in ("running", "stopped"):
        return "恢复" if ctx.state.get("status") == "removed" else "首装"
    if not previous:
        return "旧版本首次核对，更新前请手动备份"
    changes = []
    for attr in ("versions", "images", "revisions", "files"):
        old, new = previous.get(attr, {}), ctx.target[attr]
        changes.extend(k for k in sorted(old.keys() | new.keys()) if old.get(k) != new.get(k) and k not in changes)
    for attr,label in (("config","配置"), ("toolkit","部署脚本")):
        if previous.get(attr) != ctx.target[attr]:
            changes.append(label)
    return "更新 " + "、".join(changes) if changes else "版本与配置未变化，检查并启动"


def details(ctx, previous):
    """Only expose public release identifiers. Configuration values can be secrets."""
    for category in ("versions", "images", "revisions"):
        old = previous.get(category, {})
        for name, value in ctx.target[category].items():
            if old.get(name) != value:
                label = {"versions": "源码", "images": "镜像", "revisions": "构建提交"}[category]
                print(label, name, old.get(name, "未记录"), "→", value)
    if previous and ctx.target["config"] != previous.get("config"):
        keys = config(ctx).keys() | ctx.previous_config.keys()
        print("变更配置项", ", ".join(k for k in sorted(keys)
                                     if ctx.config.get(k) != ctx.previous_config.get(k)))
