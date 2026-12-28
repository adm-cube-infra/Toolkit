import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import leaf
import release
import web


class LeafTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.data = Path(tmp).resolve() / "data"
        self.data.mkdir()
        self.ctx = SimpleNamespace(kind="overleaf", data=self.data, root=ROOT,
            file=self.data.parent / "config.yaml", config={}, state={"web": {"dirs": {}}},
            images={"ayakaleaf":"web", "git-bridge":"git"},
            revisions={"ayakaleaf":"a", "git-bridge":"a"})

    def test_pinned_even_with_prebuilt_images(self):
        result = release.target(self.ctx)
        self.assertIn(leaf.REPO, result["versions"])
        self.assertNotIn("Ayakaleaf", result["versions"])
        self.ctx.config["build"] = True
        self.assertIn("Ayakaleaf", release.target(self.ctx)["versions"])

    def test_restore_plan_reads_staged_config(self):
        stage = self.data.parent / "stage"
        env = stage / "data" / leaf.FOLDER / "config/variables.env"
        env.parent.mkdir(parents=True)
        self.ctx.file = stage / "config.yaml"
        env.write_text("OVERLEAF_APP_NAME=one")
        before = release.target(self.ctx)
        env.write_text("OVERLEAF_APP_NAME=two")
        self.assertNotEqual(before["files"], release.target(self.ctx)["files"])

    def test_logo_source_and_guards(self):
        original = leaf.logo(self.data, ROOT)
        path = leaf.root(self.ctx) / "config/logo.png"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"not a png")
        with self.assertRaises(ValueError):
            leaf.logo(self.data, ROOT)
        path.unlink()
        path.symlink_to(ROOT / "templates/overleaf/logo.png")
        with self.assertRaises(ValueError):
            leaf.logo(self.data, ROOT)
        path.unlink()
        path.write_bytes(original)
        self.assertEqual(leaf.logo(self.data, ROOT), original)

    def test_quic_shared_until_last_instance_and_reverted_on_error(self):
        shared = self.data / "00-cube-toolkit-quic.conf"
        sites = [self.data / ("cube-00000000-0000-0000-0000-00000000000%d.conf" % i)
                 for i in (1, 2)]
        with patch.object(web, "NGINX", self.data), patch.object(web, "run") as run:
            for site in sites:
                site.write_text("listen 443 quic;")
                web.reload_nginx(self.ctx)
                self.assertEqual(shared.read_text().count("reuseport"), 1)
            sites[0].unlink()
            web.reload_nginx(self.ctx)
            self.assertTrue(shared.exists())
            sites[1].unlink()
            run.side_effect = RuntimeError("reload failed")
            with self.assertRaises(RuntimeError):
                web.reload_nginx(self.ctx)
            self.assertTrue(shared.exists())
            run.side_effect = None
            web.reload_nginx(self.ctx)
            self.assertFalse(shared.exists())

    def test_native_commands(self):
        native = leaf.root(self.ctx) / "bin"
        for op in ("start", "stop", "logs"):
            self.assertEqual(leaf.command(self.ctx, op), [native / op])
        self.assertEqual(leaf.command(self.ctx, "up", "-d", "sharelatex")[0], native / "up")
        for args in (("up", "-d", "mongo"), ("exec", "mongo"), ("down",)):
            self.assertEqual(leaf.command(self.ctx, *args), [native / "docker-compose", *args])

    def test_move_without_copying_and_refuse_existing(self):
        c = self.ctx
        c.instance = "test"
        dirs = c.state["web"]["dirs"]
        for name in ("git", "mongo", "mongo-config", "redis", "overleaf"):
            src = self.data / name
            src.mkdir()
            dirs[str(src)] = web.stamp(src)
        original = dirs[str(self.data / "git")]
        c.state["status"] = "running"
        with self.assertRaises(ValueError):
            web.nest_existing(c, [])
        c.state["status"] = "stopped"
        with patch.object(web, "compose"), patch.object(web, "output", return_value=""):
            web.nest_existing(c, [])
            self.assertEqual(web.stamp(leaf.root(c) / "data/git-bridge"), original)
            self.assertTrue(c.state["web"]["legacy_rdb"])
            with self.assertRaises(ValueError):
                web.nest_existing(c, [])
