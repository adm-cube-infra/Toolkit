"""Local, serialized per-host lifecycle commands."""

import copy
import fcntl
import importlib
import json
import os
import platform
import re
import shutil
import subprocess as sp
import sys
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import release
import distribution

import archive
WEB = ("usage", "ai", "overleaf")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def write(path, text):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def canonical(value):
    require(
        str(uuid.UUID(str(value))) == value
        and uuid.UUID(value).int not in (0, 2**128 - 1),
        "请使用完整小写 UUID",
    )
    return value


def guard_path(data):
    require(data.resolve() == data, "数据目录含符号链接")
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        mount = Path(line.split()[4])
        require(
            mount != data and data not in mount.parents,
            "实例目录内存在额外挂载 " + str(mount),
        )


def stamp(path):
    st = path.stat()
    return [st.st_dev, st.st_ino]


class Context:
    def __init__(self, action, restore_from=None):
        self.root = ROOT
        self.action = action
        require(not os.path.lexists(ROOT / "runtime/restore.pending"), "上次恢复未完成，禁止启动")
        require(re.fullmatch(r"/[a-zA-Z0-9._/-]+", str(ROOT)), "Toolkit 路径仅支持英文、数字、点、连字符和下划线")
        self.runtime = ROOT / "runtime"
        source = restore_from or ROOT
        self.file = source / "config.yaml"
        require(
            self.file.is_file()
            and not self.file.is_symlink()
            and self.file.stat().st_nlink == 1,
            "请先准备 config.yaml",
        )
        self.file.chmod(0o600)
        self.config = c = yaml.safe_load(self.file.read_text())
        require(
            c["version"] == 1 and c["kind"] in (*WEB, "management", "compute"),
            "不支持此配置或版本",
        )
        self.kind = c["kind"]
        self.instance = canonical(c["instance"])
        if self.kind != "management":
            url = urlsplit(c["portal"])
            require(
                url.scheme == "https"
                and url.hostname
                and not url.username
                and url.path in ("", "/")
                and not url.query
                and not url.fragment,
                "门户必须为 HTTPS 站点根地址",
            )
        self.arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
        self.data = ROOT / "data"
        require(self.runtime.resolve() == self.runtime, "runtime 路径异常")
        if not restore_from:
            self.runtime.mkdir(mode=0o700, exist_ok=True)
            self.runtime.chmod(0o700)
        self.record = source / "runtime/state.json"
        require(not self.record.is_symlink(), "状态文件不可为链接")
        self.state = json.loads(self.record.read_text()) if self.record.exists() else {}
        require(not self.record.exists() or isinstance(self.state, dict) and self.state.get("status") in
                ("running", "stopped", "removed", "new"), "实例状态损坏，请恢复状态记录")
        self.original = copy.deepcopy(c)
        self.initial = c.pop("bootstrap", {})
        if (self.kind == "management" and not self.state.get("installed_config")
                and type(self.initial) is dict and "admin_email" in c["portal"]):
            require("admin_email" not in self.initial, "重复的初始邮箱")
            self.initial["admin_email"] = c["portal"].pop("admin_email")
        allowed = {"admin_email", "admin_password", "client_cache", "crypto"} if self.kind == "management" else {"token"}
        require(type(self.initial) is dict and self.initial.keys() <= allowed,
                "bootstrap 字段无效")
        if self.state.get("cleanup_pending") and not restore_from:
            require(action == "up", "请先执行 bin/up 完成配置清理")
        elif "bootstrap" in self.original or "token" in c:
            status = self.state.get("status", "new")
            require(not restore_from and (status == "new" or
                    status == "removed" and self.kind != "management"),
                    "已初始化，请移除 bootstrap 或接入令牌")
        if self.kind != "management":
            if "token" in self.initial:
                require("token" not in c, "重复的接入令牌")
                c["token"] = self.initial["token"]
            if "token" in c:
                require(type(c["token"]) is str and c["token"], "接入令牌无效")
        else:
            require("token" not in c, "管理端不接受接入令牌")
            for field in ("admin_email", "admin_password", "client_cache"):
                if field in self.initial:
                    require(type(self.initial[field]) is str, "请核对 bootstrap." + field)
            if "admin_password" in self.initial:
                require(re.fullmatch(r"[a-zA-Z0-9_+.!@%=-]{16,128}", self.initial["admin_password"]),
                        "初始密码需要 16 至 128 位字母、数字或 _+.!@%=-")
            if "client_cache" in self.initial:
                require("client_cache" not in c, "重复的 client_cache")
                c["client_cache"] = self.initial["client_cache"]
        self.previous_config = copy.deepcopy(self.state.get("installed_config", release.config(self)))
        self.images = {}
        self.revisions = {}
        for line in (ROOT / "images.lock").read_text().splitlines():
            ref, revision = line.split()
            require(
                re.fullmatch(
                    r"ghcr.io/adm-cube-infra/cube-[a-z-]+:[\w.-]+@sha256:[0-9a-f]{64}",
                    ref,
                ),
                "镜像锁无效",
            )
            key = ref.split("/cube-")[1].split(":")[0]
            require(key not in self.images, "镜像锁重复")
            require(re.fullmatch("[a-f0-9]{40}", revision), "镜像构建来源无效")
            self.revisions[key] = revision
            self.images[key] = ref
        self.module = importlib.import_module("web" if self.kind in WEB else self.kind)
        self.identity = dict(
            instance=self.instance,
            kind=self.kind,
            root=str(ROOT),
            portal=c.get("portal") if self.kind != "management" else None,
        )
        if not restore_from:
            self.verify()
            if self.state.get("cleanup_pending"):
                require(action == "up", "请先执行 bin/up 完成配置清理")
                self.finish_cleanup()
                self.original = copy.deepcopy(self.config)
                self.initial = {}

    def finish_cleanup(self):
        # The completed state is durable before touching the source file.
        # Match the exact old file without storing a password-derived digest.
        current = yaml.safe_load(self.file.read_text())
        clean = self.state["installed_config"]
        if current != clean:
            st = self.file.stat()
            require([st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size] == self.state["cleanup_pending"]
                    and current == self.original, "初始化已完成，配置文件已变更，请核对并手动移除一次性字段")
            write(self.file, yaml.safe_dump(clean, allow_unicode=True, sort_keys=False))
        self.config = copy.deepcopy(clean)
        self.initial = {}
        self.original = copy.deepcopy(clean)
        self.state.pop("cleanup_pending")
        self.save()

    def pending_migration(self):
        marker = self.runtime / "migrate.pending"
        error = "迁移现场不完整或不匹配，拒绝接管，保留原目录，请改用空白目标目录"
        require(marker.is_file() and marker.resolve() == marker and marker.stat().st_nlink == 1, error)
        try:
            journal = json.loads(marker.read_bytes())
            state = journal["state"]
            owner = self.data / ".owner"
            require(state["identity"] == self.identity and state["directory"] == stamp(self.data)
                    and owner.is_file() and owner.resolve() == owner and owner.stat().st_nlink == 1
                    and owner.read_text() == state["owner"] and state["status"] == "new"
                    and re.fullmatch("[a-f0-9]{64}", journal["fingerprint"]), error)
            for path, expected in state["standalone_dirs"].items():
                require(Path(path).resolve().is_relative_to(self.data) and stamp(Path(path)) == expected, error)
        except (KeyError, TypeError, OSError, ValueError) as exc:
            raise ValueError(error) from exc
        return journal

    def verify(self):
        guard_path(self.data)
        if not self.state:
            if (self.runtime / "migrate.pending").exists() and self.data.exists():
                self.pending_migration()
                require(self.action == "migrate", "副本已落地，请对同一冷副本重新执行 bin/migrate 以核验并完成登记")
                return
            require(self.action == "migrate" or not (self.runtime / "migrate.pending").exists(),
                    "旧站迁移未完成，请重新执行 bin/migrate，拒绝初始化空站")
            if self.data.exists():
                require(self.action != "migrate", "迁入需要全新目录")
                self.check_adoption()
            return
        require(self.state["identity"] == self.identity, "配置身份与本地记录不一致")
        require(stamp(self.data) == self.state["directory"], "目录已替换")
        owner = self.data / ".owner"
        require(
            not owner.is_symlink() and owner.read_text() == self.state["owner"],
            "目录所有权不符",
        )

    def check_adoption(self):
        guard_path(self.data)
        require(self.data.is_dir(), "data 必须是目录")
        if not any(self.data.iterdir()):
            return
        receipt = self.runtime / "init.json"
        require(receipt.is_file() and not receipt.is_symlink()
                and json.loads(receipt.read_text()) == dict(identity=self.identity, directory=stamp(self.data))
                and not os.path.lexists(self.data / ".owner"), "数据目录已存在，请核对后执行 bin/init --force")

    def save(self):
        write(self.record, json.dumps(self.state, indent=2, ensure_ascii=False) + "\n")

    def register(self, staged=None, fingerprint=None):
        if self.state:
            return
        if staged is None:
            if self.data.exists():
                self.check_adoption()
                self.data.chmod(0o700)
            else:
                self.data.mkdir(mode=0o700)
        else:
            import leaf
            require(not os.path.lexists(self.data), "目标 data 已存在")
            dirs = leaf.standalone(staged / leaf.FOLDER, self.config)
            self.state["standalone_dirs"] = {
                str(self.data / d.relative_to(staged)): stamp(d) for d in dirs
            }
            self.state["standalone_images"] = leaf.db_images(staged / leaf.FOLDER / "config")[1]
        self.state.update(
            identity=self.identity,
            directory=stamp(staged or self.data),
            owner=str(uuid.uuid4()),
            status="new",
        )
        write((staged or self.data) / ".owner", self.state["owner"])
        if staged is not None:
            write(self.runtime / "migrate.pending", json.dumps({"fingerprint": fingerprint, "state": self.state}))
            staged.rename(self.data)
        self.save()
        (self.runtime / "init.json").unlink(missing_ok=True)

    def source(self, name):
        versions = {
            n: (b, h)
            for n, b, h in (
                line.split()
                for line in (ROOT / "versions.lock").read_text().splitlines()
            )
        }
        _, rev = versions[name]
        require(re.fullmatch("[a-f0-9]{40}", rev) and (name.isalpha() or name == "Ayakaleaf-toolkit"), "组件锁无效")
        dst = self.runtime / "src" / name
        require(dst.resolve() == dst, "源码目录含链接")
        if (dst / ".git").exists():
            if (
                sp.check_output(
                    ["git", "-C", dst, "rev-parse", "HEAD"], text=True
                ).strip()
                == rev
            ):
                return dst
        elif dst.exists():
            require((self.runtime / "offline").is_file(), "无版本信息，请核对离线源码")
            recorded = self.state.get("applied", {}).get("versions", {}).get(name)
            require(not recorded or recorded == rev or
                    (dst / ".cube-commit").is_file() and (dst / ".cube-commit").read_text().strip() == rev,
                    "离线组件版本已变化，请先核对并更新离线源码 " + name)
            return dst
        dst.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dst.parent) as td:
            new = Path(td) / name
            sp.run(["git", "init", "-q", new], check=True)
            sp.run(
                [
                    "git",
                    "-C",
                    new,
                    "fetch",
                    "--depth=1",
                    f"https://github.com/adm-cube-infra/{name}.git",
                    rev,
                ],
                check=True,
            )
            sp.run(["git", "-C", new, "checkout", "--detach", rev], check=True)
            if dst.exists():
                dst.rename(Path(td) / "old")
            new.rename(dst)
        return dst

    def lifecycle(self, op):
        self.verify()
        self.module.lifecycle(self, op)

    def backup(self):
        require(self.state["status"] in ("running", "stopped"), "请先完成部署")
        if hasattr(self.module, "verify"):
            self.module.verify(self)
        restart = self.state["status"] == "running"
        try:
            if restart:
                self.lifecycle("stop")
            archive.create(self)
        finally:
            if restart:
                self.lifecycle("start")

    def purge(self):
        require(self.state["status"] == "removed", "请先执行 remove")
        require(
            self.kind in WEB,
            "管理端及计算节点需单独复核系统账号及登录配置，不可自动清除",
        )
        guard_path(self.runtime)
        require(
            self.data not in self.root.parents
            and self.runtime not in self.data.parents,
            "实例路径交叠",
        )
        print("永久删除", self.data, self.runtime, self.file, "保留 backups")
        for path in sorted(self.data.iterdir()):
            print("  ", path)
        require(
            input("输入 DELETE 确认：") == "DELETE"
            and input("输入实例 UUID：") == self.instance,
            "已取消",
        )
        self.verify()
        if hasattr(self.module, "verify"):
            self.module.verify(self)
        guard_path(self.runtime)
        shutil.rmtree(self.data)
        self.file.unlink()
        shutil.rmtree(self.runtime)

    def execute(self):
        op = self.action
        if self.state.get("recovery_pending"):
            require(op in ("check", "plan", "up") and self.config == self.previous_config
                    and release.target(self) == self.state["applied"], "恢复后请先使用原配置执行 bin/up")
        m = self.module
        s = self.state
        if op == "build":
            require(self.kind in WEB, "只有 Web 组件提供镜像构建")
        if op in ("check", "plan", "up", "prepare", "upgrade", "build"):
            existing = s.get("status") in ("running", "stopped")
            if op == "upgrade":
                require(existing, "请先完成首次安装")
            if op == "build":
                self.config["build"] = True
            selected = distribution.identity(self.root)
            print("当前目标", distribution.describe(selected), flush=True)
            installed = s.get("distribution")
            if installed:
                print("上次成功应用", distribution.describe(installed), flush=True)
                require(distribution.order(selected["version"]) >= distribution.order(installed["version"]),
                        "在役实例不支持直接降级，请按恢复指南处理")
            previous = s.get("applied", {})
            self.target = release.target(self)
            m.check(self)
            print(self.kind, self.instance, release.describe(self, previous), flush=True)
            if op == "plan":
                release.details(self, previous)
            if op in ("check", "plan"):
                return
            original = self.original
            st = self.file.stat()
            require(yaml.safe_load(self.file.read_text()) == original, "执行期间配置文件已变化，请重新核对")
            if s.get("status") == "stopped":
                (self.data / ".cube-stopped.json").unlink(missing_ok=True)
            self.register()
            if op == "prepare":
                m.prepare(self)
                return
            if existing:
                if self.target == previous and op == "up" and not self.config.get("token"):
                    if hasattr(m, "unchanged"):
                        m.unchanged(self)
                    else:
                        self.lifecycle("start")
                    s.update(status="running", distribution=selected)
                    self.save()
                    return
                require(not self.config.get("token"), "已有实例更新不接受新的注册令牌")
                if hasattr(m, "preflight"):
                    m.preflight(self, previous)
                before = copy.deepcopy(s.get("release", {}))
                if getattr(self, "config_only", False):
                    m.reconfigure(self, previous)
                    s.update(installed_config=release.config(self), applied=self.target, distribution=selected)
                    self.save()
                    print("配置更新完成")
                    return
                print("更新不会自动冷备，请在变更前手动执行 bin/backup", flush=True)
                if self.kind == "management" and s["status"] == "running":
                    desired = self.config
                    try:
                        self.config = self.previous_config
                        self.lifecycle("stop")
                    finally:
                        self.config = desired
                m.update(self, previous)
                # A pre-MySQL binding image only understands SQLite.
                if self.kind == "ai" and s.get("web", {}).pop("skip_image_rollback", False):
                    s.pop("previous", None)
                else:
                    s["previous"] = before
            else:
                m.prepare(self)
                m.up(self)
            self.config.pop("token", None)
            self.config.pop("client_cache", None)
            if op == "build" and not original.get("build"):
                self.config.pop("build", None)

            applied = self.target
            if self.kind in ("compute", "overleaf"):
                # Includes the native variables.env created on first installation.
                applied = release.target(self)
            if self.kind == "management" and s.get("status") == "removed":
                # Restoration uses the retained binaries. Do not pretend a new release ran.
                applied = previous
                print("原管理实例已恢复，再执行 bin/up 检查待升级版本")
            else:
                s["distribution"] = selected
            s.update(status="running", release=self.images, applied=applied,
                     installed_config=release.config(self))
            if self.config != original:
                s["cleanup_pending"] = [st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size]
                self.save()
                self.finish_cleanup()
        else:
            require(s, "未找到此实例的部署记录")
            if s.get("installed_config") and op != "collect":
                self.config = self.previous_config
            if op == "purge":
                return self.purge()
            if op == "backup":
                return self.backup()
            if op == "collect":
                require(
                    self.kind == "compute" and s["status"] == "running",
                    "仅运行中的计算节点支持采集配置",
                )
                return m.collect(self)
            if op == "rollback":
                require(
                    self.kind in WEB and s.get("previous"), "无可回退镜像，请核对备份"
                )
                (self.data / ".cube-stopped.json").unlink(missing_ok=True)
                self.images = s["previous"]
                m.up(self)
                s.pop("applied", None)
                s.pop("distribution", None)
                s.update(status="running", previous=s["release"], release=self.images)
            else:
                require(
                    op in ("start", "stop", "restart", "logs", "status", "remove"),
                    "未知命令",
                )
                if s["status"] == "removed" and op in ("remove", "status"):
                    print("已卸载，数据保留", self.data)
                    return
                require(s["status"] in ("running", "stopped"), "请先完成 bin/up")
                if op in ("start", "restart", "remove"):
                    (self.data / ".cube-stopped.json").unlink(missing_ok=True)
                self.lifecycle(op)
                if op not in ("logs", "status"):
                    s["status"] = {"stop": "stopped", "remove": "removed"}.get(
                        op, "running"
                    )
        self.save()
        if op == "stop":
            # Only the stopped instance can reconstitute lost local metadata.
            write(self.data / ".cube-stopped.json", self.record.read_text())
        print(self.kind, self.instance, s["status"])


def authorize_data(runtime, data, identity):
    runtime.mkdir(mode=0o700, exist_ok=True)
    write(runtime / "init.json", json.dumps(dict(identity=identity, directory=stamp(data))))


def initialize(force=False):
    config, data, runtime = (ROOT / name for name in ("config.yaml", "data", "runtime"))
    record = runtime / "state.json"
    guard_path(data)
    guard_path(runtime)
    for path in (config, record):
        require(not os.path.lexists(path) or
                path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1,
                "拒绝覆盖链接或特殊文件")
    require(not any(os.path.lexists(runtime / f) for f in ("restore.pending", "migrate.pending")),
            "恢复或迁入未完成，请先完成原操作")
    state = json.loads(record.read_text()) if record.exists() else {}
    stopped = data / ".cube-stopped.json"
    if force and not record.exists() and stopped.is_file():
        require(not stopped.is_symlink() and stopped.stat().st_nlink == 1
                and stopped.stat().st_uid == os.getuid() and stopped.stat().st_mode & 0o077 == 0
                and data.stat().st_uid == os.getuid() and data.stat().st_mode & 0o022 == 0,
                "停服记录权限异常")
        state = json.loads(stopped.read_text())
        require(state.get("status") == "stopped" and state.get("installed_config"), "停服记录异常")
    require(not data.exists() or data.is_dir(), "data 必须是目录")
    occupied = config.exists() or (data.exists() and any(data.iterdir())) or record.exists() or (runtime.exists() and any(runtime.iterdir()))
    if occupied and not force:
        if state.get("status") == "new":
            raise ValueError("初始化未完成，请执行 bin/up 继续")
        raise ValueError("已有配置，请核对后执行 bin/up" if config.exists() else "已有数据或部署记录，请恢复配置")
    if occupied:
        require(state.get("status") != "running", "请先执行 bin/stop")
        current = {}
        if config.exists():
            try:
                raw = yaml.safe_load(config.read_text())
                if isinstance(raw, dict):
                    current = raw
            except yaml.YAMLError:
                pass
        ident = state.get("identity") or current
        print("实例", ident.get("instance", "未知"), "服务", ident.get("kind", "未知"))
        print("数据目录", data, "只覆盖", config, "不清除其他文件、不自动备份。配置冲突可能导致身份失效。")
        require(input("输入 FORCE 确认覆盖：") == "FORCE", "已取消")
        if state:
            require(ident.get("root") == str(ROOT) and data.is_dir()
                    and stamp(data) == state.get("directory") and not (data / ".owner").is_symlink()
                    and (data / ".owner").read_text() == state["owner"], "实例目录或所有权不一致，请先恢复实例")
        if state.get("installed_config"):
            saved = state["installed_config"]
            require(saved["instance"] == ident["instance"] and saved["kind"] == ident["kind"],
                    "实例身份不一致，拒绝覆盖")
            if not record.exists():
                runtime.mkdir(mode=0o700, exist_ok=True)
                write(record, json.dumps(state, ensure_ascii=False))
            write(config, yaml.safe_dump(saved, sort_keys=False, allow_unicode=True))
            print("已恢复上次生效的配置，数据保留")
            return
        if not state:
            require(not os.path.lexists(data / ".owner"), "原实例部署记录缺失，请先恢复 runtime/state.json")
        if current.get("version") == 1 and current.get("kind") in (*WEB, "compute", "management") and current.get("instance"):
            kind = current["kind"]
            identity = dict(instance=canonical(current["instance"]), kind=kind, root=str(ROOT),
                            portal=current.get("portal") if kind != "management" else None)
            require(not state or identity == ident, "实例身份不一致")
            if not state and data.exists() and any(data.iterdir()):
                authorize_data(runtime, data, identity)
            config.chmod(0o600)
            print("保留现有实例配置，请核对后执行 bin/up")
            return
        require(ident.get("kind", "management") == "management",
                "请从门户下载同一实例的接入配置")
        uid = canonical(ident["instance"]) if ident.get("instance") else str(uuid.uuid4())
    else:
        uid = str(uuid.uuid4())
    text = (ROOT / "config.example.yaml").read_text().replace("INSTANCE_UUID", uid)
    if occupied:
        write(config, text)
        if not state and data.exists() and any(data.iterdir()):
            authorize_data(runtime, data, dict(instance=uid, kind="management", root=str(ROOT), portal=None))
    else:
        with open(config, "x", opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
            f.write(text)
    print("请检查 config.yaml 中的站点、证书与 SMTP 设置后执行 bin/up")


def main():
    os.umask(0o077)
    require(os.getuid() == 0, "需要 root")
    if sys.argv[1:2] == ["rekey-hosts"]:
        import rekey
        with open("/run/cube-toolkit.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return rekey.run(Context("rekey-hosts"), sys.argv[2:])
    if sys.argv[1:2] == ["migrate"]:
        import leaf
        check = sys.argv[2:3] == ["--check"]
        require(len(sys.argv) == (4 if check else 3), "用法 bin/migrate [--check] /旧站目录")
        with open("/run/cube-toolkit.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            ctx = Context("migrate")
            require(ctx.kind == "overleaf" and ctx.config.get("token") and not ctx.state,
                    "只支持使用门户新发的 Overleaf 配置迁入空实例")
            pending = ctx.runtime / "migrate.pending"
            if not check and not ctx.data.exists():
                write(pending, ctx.instance)
            ctx.module.check_config(ctx)
            source = Path(sys.argv[-1]).resolve(strict=True)
            guard_path(source / "data")
            leaf.migrate(ctx, source, check=check)
            if not check:
                pending.unlink()
            return
    if sys.argv[1:2] == ["restore"]:
        with open("/run/cube-toolkit.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return archive.restore(ROOT, Context, stamp, sys.argv[2:])
    if sys.argv[1:2] == ["init"]:
        require(sys.argv[2:] in ([], ["--force"]), "用法 bin/init [--force]")
        with open("/run/cube-toolkit.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return initialize(bool(sys.argv[2:]))
    require(len(sys.argv) == 2, "用法 bin/<命令>")
    action = sys.argv[1]
    with open("/run/cube-toolkit.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        Context(action).execute()


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        sys.exit("本机另有部署操作正在执行")
    except sp.CalledProcessError as e:
        sys.exit(f"外部程序失败，退出码 {e.returncode}")
    except yaml.YAMLError:
        sys.exit("配置文件语法错误，请核对 YAML")
    except (ValueError, OSError, KeyError, RuntimeError) as e:
        sys.exit(str(e))
