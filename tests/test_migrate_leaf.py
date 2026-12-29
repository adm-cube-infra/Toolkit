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
        for name in ("images.lock", "versions.lock", "version"):
            (self.dst / name).write_bytes((main.ROOT / name).read_bytes())
        config = dict(version=1, kind="overleaf", instance=str(uuid.uuid4()),
                      portal="https://portal.example.org", token="fixture")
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
