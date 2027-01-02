import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import main
import leaf
import web


class OfflineMigration(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.src = Path(tmp).resolve() / "old"
        self.dst = self.src.with_name("new")
        self.dst.mkdir()
        for name in ("images.lock", "versions.lock", "database.lock", "version"):
            (self.dst / name).write_bytes((main.ROOT / name).read_bytes())
        config = dict(version=1, kind="overleaf", instance=str(uuid.uuid4()),
                      portal="https://portal.example.org", bootstrap={"token": "fixture"})
        (self.dst / "config.yaml").write_text(yaml.safe_dump(config))
        self.enterContext(patch.object(main, "ROOT", self.dst))
        self.enterContext(patch.object(leaf, "offline"))
        self.enterContext(patch.object(leaf, "logo"))
        self.cfg = self.src / "config"
        self.data = self.src / "data"
        self.cfg.mkdir(parents=True)
        (self.cfg / "version").write_text("6.3.4")
        (self.cfg / "variables.env").write_text("OVERLEAF_INVITE_TOKEN_SECRET=sample\n")
        (self.cfg / "overleaf.rc").write_text("""MONGO_ENABLED=true
MONGO_VERSION=8.0
REDIS_ENABLED=true
REDIS_IMAGE=redis:7.4
REDIS_AOF_PERSISTENCE=true
GIT_BRIDGE_ENABLED=true
OVERLEAF_DATA_PATH=data/overleaf
MONGO_DATA_PATH=data/mongo
REDIS_DATA_PATH=data/redis
GIT_BRIDGE_DATA_PATH=data/git-bridge
SIBLING_CONTAINERS_ENABLED=false
""")
        for name in ("mongo", "git-bridge", "overleaf/data", "redis/appendonlydir"):
            (self.data / name).mkdir(parents=True)
        (self.data / ".gitkeep").touch()
        (self.data / "mongo/mongod.lock").touch()
        for name in ("mongo/WiredTiger", "mongo/WiredTiger.wt", "redis/appendonlydir/base.rdb"):
            (self.data / name).write_text("payload")
        (self.data / "redis/appendonlydir/appendonly.aof.manifest").write_text("file base.rdb seq 1 type b\n")

    def run_copy(self):
        leaf.migrate(main.Context("migrate"), self.src)

    def test_copy_and_verify(self):
        initial = leaf.fingerprint(self.src)
        self.run_copy()
        ctx = main.Context("up")
        self.assertEqual(initial, leaf.fingerprint(self.src))
        self.assertEqual(initial, leaf.fingerprint(leaf.root(ctx)))
        for path, stamp in ctx.state["standalone_dirs"].items():
            self.assertEqual(main.stamp(Path(path)), stamp)
        self.assertNotEqual((self.data / "mongo/WiredTiger").stat().st_ino,
                            (leaf.root(ctx) / "data/mongo/WiredTiger").stat().st_ino)

    def test_unmanaged_and_pending_rejected(self):
        ctx = main.Context("migrate")
        (ctx.runtime / "migrate.pending").touch()
        with self.assertRaisesRegex(ValueError, "迁移未完成"):
            main.Context("up")
        ctx.data.mkdir()
        with self.assertRaisesRegex(ValueError, "拒绝接管"):
            main.Context("migrate")

    def test_busy_mongo(self):
        (self.data / "mongo/mongod.lock").write_text("123")
        with self.assertRaisesRegex(ValueError, "正常停机"):
            self.run_copy()

    def test_redis_partial(self):
        (self.data / "redis/appendonlydir/base.rdb").unlink()
        with self.assertRaisesRegex(ValueError, "AOF"):
            self.run_copy()

    def test_link_rejected(self):
        (self.data / "overleaf/data/link").symlink_to(self.dst)
        with self.assertRaisesRegex(ValueError, "链接"):
            self.run_copy()

    def test_sandbox_mismatch(self):
        with self.assertRaisesRegex(ValueError, "sandboxed_compiles"):
            leaf.standalone(self.src, {"sandboxed_compiles": True})

    def test_changed_download_during_copy(self):
        ctx = main.Context("migrate")
        config = self.dst / "config.yaml"
        updated = yaml.safe_load(config.read_text())
        updated["bootstrap"]["token"] = "replacement"
        config.write_text(yaml.safe_dump(updated))
        with self.assertRaisesRegex(ValueError, "config.yaml 发生变化"):
            leaf.migrate(ctx, self.src)
        self.assertFalse((self.dst / "data").exists())
        self.assertEqual(yaml.safe_load(config.read_text()), updated)

    def test_changed_source(self):
        with patch.object(leaf, "fingerprint", side_effect=[{}, {}, {"changed": True}]):
            with self.assertRaisesRegex(ValueError, "变化"):
                self.run_copy()
        self.assertFalse((self.dst / "data").exists())

    def test_adopt_once(self):
        ctx = main.Context("migrate")
        ctx.state["web"] = dict(native_mongo=True, importing=True)
        with patch.object(web, "compose") as compose, patch.object(web, "wait_for"), patch.object(web, "proxy"):
            web.launch_leaf(ctx, {})
            ctx.state["web"].pop("importing")
            web.launch_leaf(ctx, {})
            calls = [c.args for c in compose.call_args_list if "CUBE_ADOPT_INSTANCE_UUID" in str(c)]
            self.assertEqual(len(calls), 1)
            self.assertIn("--rm", calls[0])
            self.assertIn("CUBE_ADOPT_INSTANCE_UUID=" + ctx.instance, calls[0])

    def test_idle_compile(self):
        ctx = main.Context("migrate")
        ctx.config["sandboxed_compiles"] = True
        project = "a" * 24 + "-" + "b" * 24
        src = leaf.root(ctx) / "data/overleaf/data/compiles" / project
        mount = dict(Type="bind", Source=str(src), Destination="/compile")
        row = dict(Name="/project-" + project + "-" + "d" * 32,
                   State=dict(Status="exited", Running=False),
                   HostConfig=dict(RestartPolicy=dict(Name="no")), Mounts=[mount])
        self.assertTrue(leaf.idle_compile(ctx, row))
        for change in [dict(State=dict(Status="running", Running=True)),
                       dict(HostConfig=dict(RestartPolicy=dict(Name="always"))),
                       dict(Mounts=[mount, mount]), dict(Name="/other"),
                       dict(Mounts=[dict(mount, Source=str(ctx.data))]),
                       dict(Mounts=[dict(mount, Destination="/other")])]:
            self.assertFalse(leaf.idle_compile(ctx, row | change))
        ctx.config["sandboxed_compiles"] = False
        self.assertFalse(leaf.idle_compile(ctx, row))

    def test_source_patch_tags_independent(self):
        path = self.cfg / "overleaf.rc"
        template = path.read_text()
        for mongo in ("8.0", "8.0.38"):
            for redis in ("redis:7.4", "redis:7.4.12"):
                with self.subTest(mongo=mongo, redis=redis):
                    path.write_text(template.replace("8.0", mongo).replace("redis:7.4", redis))
                    ctx = main.Context("migrate")
                    leaf.migrate(ctx, self.src, check=True)
                    self.assertEqual(leaf.db_images(self.cfg)[1],
                                     {"mongo": "mongo:" + mongo, "redis": redis})
                    self.assertFalse(ctx.record.exists() or ctx.data.exists())

    def test_custom_refs_and_registry_port(self):
        rc = self.cfg / "overleaf.rc"
        rc.write_text(rc.read_text().replace("8.0", "'8.0.38' # tag").replace("redis:7.4", "redis:7.4.12")
                      + "MONGO_IMAGE=registry.example.org:5000/data/mongo\n")
        self.run_copy()
        self.assertEqual(main.Context("up").state["standalone_images"],
                         {"mongo": "registry.example.org:5000/data/mongo:8.0.38", "redis": "redis:7.4.12"})

    def test_dont_evaluate_rc(self):
        rc = self.cfg / "overleaf.rc"
        for image in ["$(touch /tmp/bad)", "x;false", "a@b", "--bad", "`id`", "a:1\\nX=1", "a:$VAR"]:
            with self.subTest(image=image):
                with self.assertRaises(ValueError):
                    rc.write_text("MONGO_VERSION=8.0\nREDIS_IMAGE='" + image + "'\n")
                    leaf.db_images(self.cfg)

    def test_check_without_stopping_or_registering(self):
        (self.data / "mongo/mongod.lock").write_text("123")
        ctx = main.Context("migrate")
        with patch.object(leaf, "offline", side_effect=AssertionError):
            leaf.migrate(ctx, self.src, check=True)
        self.assertFalse(ctx.record.exists() or ctx.data.exists() or (ctx.runtime / "migrate.pending").exists())

    def test_owner_failure(self):
        write = main.write
        def inject(path, data):
            if path.name == ".owner":
                raise OSError(28, "no space")
            write(path, data)
        with patch.object(main, "write", inject), self.assertRaises(OSError):
            self.run_copy()
        self.assertFalse((self.dst / "data").exists())
        self.run_copy()
        self.assertEqual(main.Context("up").state["status"], "new")

    def interrupt_copy(self):
        ctx = main.Context("migrate")
        with patch.object(main.Context, "save", side_effect=OSError(28, "no space")), self.assertRaises(OSError):
            self.run_copy()
        self.assertTrue((ctx.data / ".owner").is_file())
        self.assertFalse(ctx.record.exists())
        with self.assertRaisesRegex(ValueError, "已落地"):
            main.Context("up")
        return ctx

    def test_resume_after_rename(self):
        ctx = self.interrupt_copy()
        identity = main.stamp(ctx.data)
        with patch.object(leaf.subprocess, "run", side_effect=AssertionError):
            self.run_copy()
        self.assertEqual(main.Context("up").state["directory"], identity)

    def test_resume_changed_source_rejected(self):
        ctx = self.interrupt_copy()
        (self.data / "overleaf/data/new").touch()
        with self.assertRaisesRegex(ValueError, "变化"):
            self.run_copy()
        self.assertFalse(ctx.record.exists())

    def test_resume_changed_copy_rejected(self):
        ctx = self.interrupt_copy()
        (leaf.root(ctx) / "data/mongo/WiredTiger").write_text("changed")
        with self.assertRaisesRegex(ValueError, "变化"):
            self.run_copy()
        self.assertFalse(ctx.record.exists())

    def test_resume_foreign_marker_rejected(self):
        ctx = self.interrupt_copy()
        (ctx.data / ".owner").write_text("untrusted")
        with self.assertRaisesRegex(ValueError, "拒绝接管"):
            self.run_copy()

    def test_resolve_once(self):
        ctx = main.Context("migrate")
        ctx.state["standalone_images"] = {"mongo": "mongo:8.0.38", "redis": "redis:7.4.12"}
        pins = {n:n+"@sha256:"+"a"*64 for n in ("mongo","redis")}
        with patch.object(web.subprocess, "run", return_value=type("Result", (), {"returncode": 1})), \
             patch.object(web, "output", side_effect=['["'+p+'"]' for p in pins.values()]), \
             patch.object(web, "run") as run:
            web.lock_database_images(ctx)
            self.assertEqual(ctx.state["database_images"], pins)
            web.lock_database_images(ctx)
            self.assertEqual([c.args[2] for c in run.call_args_list],
                             ["mongo:8.0.38", "redis:7.4.12", *pins.values()])
