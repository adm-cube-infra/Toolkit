"""Local, serialized per-host lifecycle commands."""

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
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
STORE = Path("/var/lib/cube")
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
    def __init__(self, action):
        self.root = ROOT
        self.action = action
        self.runtime = ROOT / "runtime"
        self.file = ROOT / "config.yaml"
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
        self.data = STORE / self.instance
        require(self.runtime.resolve() == self.runtime, "runtime 路径异常")
        self.runtime.mkdir(mode=0o700, exist_ok=True)
        self.runtime.chmod(0o700)
        self.record = self.runtime / "state.json"
        require(not self.record.is_symlink(), "状态文件不可为链接")
        self.state = json.loads(self.record.read_text()) if self.record.exists() else {}
        self.images = {}
        for line in (ROOT / "images.lock").read_text().splitlines():
            ref, _ = line.split()
            require(
                re.fullmatch(
                    r"ghcr.io/adm-cube-infra/cube-[a-z-]+:[\w.-]+@sha256:[0-9a-f]{64}",
                    ref,
                ),
                "镜像锁无效",
            )
            self.images[ref.split("/cube-")[1].split(":")[0]] = ref
        self.module = importlib.import_module("web" if self.kind in WEB else self.kind)
        self.identity = dict(
            instance=self.instance,
            kind=self.kind,
            root=str(ROOT),
            portal=c.get("portal") if self.kind != "management" else None,
        )
        self.verify()

    def verify(self):
        guard_path(self.data)
        if not self.state:
            require(not self.data.exists(), "数据目录已存在，拒绝接管")
            return
        require(self.state["identity"] == self.identity, "配置身份与本地记录不一致")
        require(stamp(self.data) == self.state["directory"], "目录已替换")
        owner = self.data / ".owner"
        require(
            not owner.is_symlink() and owner.read_text() == self.state["owner"],
            "目录所有权不符",
        )

    def save(self):
        write(self.record, json.dumps(self.state, indent=2, ensure_ascii=False) + "\n")

    def register(self):
        if self.state:
            return
        STORE.mkdir(mode=0o755, parents=True, exist_ok=True)
        self.data.mkdir(mode=0o700)
        self.state.update(
            identity=self.identity,
            directory=stamp(self.data),
            owner=str(uuid.uuid4()),
            status="new",
        )
        write(self.data / ".owner", self.state["owner"])
        self.save()

    def source(self, name):
        versions = {
            n: (b, h)
            for n, b, h in (
                line.split()
                for line in (ROOT / "versions.lock").read_text().splitlines()
            )
        }
        _, rev = versions[name]
        require(re.fullmatch("[a-f0-9]{40}", rev) and name.isalpha(), "组件锁无效")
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
        require(self.state["status"] in ("running", "stopped", "removed"), "未完成部署")
        if hasattr(self.module, "verify"):
            self.module.verify(self)
        dest = ROOT / "backups"
        require(not dest.is_symlink(), "备份路径异常")
        dest.mkdir(mode=0o700, exist_ok=True)
        archive = dest / f"{self.instance}-{time.time_ns()}.tar"
        tmp = archive.with_suffix(".partial")
        restart = self.state["status"] == "running"
        try:
            if restart:
                self.lifecycle("stop")
            paths = [self.data, self.file, self.record]
            if hasattr(self.module, "backup_paths"):
                paths += self.module.backup_paths(self)
            sp.run(
                [
                    "tar",
                    "--acls",
                    "--xattrs",
                    "--numeric-owner",
                    "-cf",
                    tmp,
                    "-C",
                    "/",
                    *[str(p.relative_to("/")) for p in paths if p.exists()],
                ],
                check=True,
            )
            sp.run(["tar", "-tf", tmp], stdout=sp.DEVNULL, check=True)
            tmp.rename(archive)
            print("冷备份", archive)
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
        m = self.module
        s = self.state
        if op == "build":
            require(self.kind in WEB, "只有 Web 组件提供镜像构建")
        if op == "upgrade":
            require(
                self.kind != "management",
                "管理端请按各组件升级指南更新，先执行 bin/backup",
            )
        if op == "check":
            m.check(self)
            print(self.kind, self.instance, self.arch, self.data)
            return
        if op in ("up", "prepare", "upgrade", "build"):
            m.check(self)
            self.register()
            if op == "upgrade":
                require(s["status"] == "running", "请先启动实例")
                self.backup()
                s["previous"] = s.get("release", {})
                self.save()
            if op == "build":
                self.config["build"] = True
            m.prepare(self)
            if op == "prepare":
                return
            m.up(self)
            if self.config.pop("token", None) is not None:
                write(
                    self.file,
                    yaml.safe_dump(self.config, allow_unicode=True, sort_keys=False),
                )
            s.update(status="running", release=self.images)
        else:
            require(s, "未找到此实例的部署记录")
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
                self.images = s["previous"]
                m.up(self)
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
                self.lifecycle(op)
                if op not in ("logs", "status"):
                    s["status"] = {"stop": "stopped", "remove": "removed"}.get(
                        op, "running"
                    )
        self.save()
        print(self.kind, self.instance, s["status"])


def main():
    os.umask(0o077)
    require(os.getuid() == 0, "需要 root")
    require(len(sys.argv) == 2, "用法 bin/<命令>")
    action = sys.argv[1]
    if action == "init":
        with (ROOT / "config.yaml").open("x") as f:
            f.write(
                (ROOT / "config.example.yaml")
                .read_text()
                .replace("INSTANCE_UUID", str(uuid.uuid4()))
            )
        print("请检查 config.yaml 中的站点、证书与 SMTP 设置后执行 bin/up")
        return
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
