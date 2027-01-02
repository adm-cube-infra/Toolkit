"""Isolated command checks. No Docker, root or access to a real instance required."""

import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import main


class CommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "database.lock").write_bytes((main.ROOT / "database.lock").read_bytes())
        (self.root / "images.lock").write_bytes(
            (main.ROOT / "images.lock").read_bytes()
        )
        (self.root / "versions.lock").write_bytes((main.ROOT / "versions.lock").read_bytes())
        (self.root / "version").write_bytes((main.ROOT / "version").read_bytes())
        self.config = dict(
            kind="usage",
            version=1,
            instance=str(uuid.uuid4()),
            portal="https://portal.example.org",
            token="temporary",
        )
        self.save()
        self.events = []
        event = self.events.append
        self.adapter = SimpleNamespace(
            check=lambda ctx: event("check"),
            prepare=lambda ctx: event("prepare"),
            up=lambda ctx: event("up"),
            lifecycle=lambda ctx, op: event(op),
        )
        for p in (
            patch.object(main, "ROOT", self.root),
            patch.object(main.importlib, "import_module", return_value=self.adapter),
        ):
            p.start()
            self.addCleanup(p.stop)

    def save(self):
        (self.root / "config.yaml").write_text(yaml.safe_dump(self.config))

    def execute(self, op):
        c = main.Context(op)
        c.execute()
        return c

    def test_partial_stop_still_restarts(self):
        self.execute("up")

        def lifecycle(ctx, op):
            self.events.append(op)
            if op == "stop":
                raise RuntimeError("interrupted")

        self.adapter.lifecycle = lifecycle
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.execute("backup")
        self.assertEqual(self.events[-2:], ["stop", "start"])

    def test_repeat(self):
        first = self.execute("up")
        self.assertNotIn("token", yaml.safe_load(first.file.read_text()))
        self.assertEqual(self.execute("up").state, first.state)
        for key, value in [
            ("instance", str(uuid.uuid4())),
            ("kind", "ai"),
            ("portal", "https://other.example.org"),
        ]:
            old = self.config[key]
            self.config[key] = value
            self.save()
            with self.assertRaises(ValueError):
                self.execute("remove")
            self.config[key] = old

    def test_protect_unknown_data(self):
        data = self.root / "data"
        data.mkdir(parents=True)
        (data/"keep").write_text("private")
        with self.assertRaises(ValueError):
            self.execute("up")

    def test_remove(self):
        c = self.execute("up")
        self.execute("stop")
        self.assertTrue(c.file.exists())
        self.execute("remove")
        self.execute("remove")
        self.assertEqual(self.events.count("remove"), 1)
        with patch.object(
            __import__("builtins"), "input", side_effect=["DELETE", "invalid"]
        ), self.assertRaises(ValueError):
            self.execute("purge")
        self.assertTrue(c.data.exists())
        original = c.data.rename(self.root / "old")
        c.data.mkdir()
        (c.data / ".owner").write_bytes((original / ".owner").read_bytes())
        with self.assertRaises(ValueError):
            self.execute("purge")
        (c.data / ".owner").unlink()
        c.data.rmdir()
        original.rename(c.data)
        with patch.object(
            __import__("builtins"), "input", side_effect=["DELETE", c.instance]
        ):
            self.execute("purge")
        self.assertFalse(c.data.exists())

    def test_validation(self):
        for value in (
            "..",
            "00000000-0000-0000-0000-000000000000",
            str(uuid.uuid4()).upper(),
        ):
            with self.assertRaises(ValueError):
                main.canonical(value)
        (self.root / "runtime").symlink_to(self.root)
        with self.assertRaises(ValueError):
            self.execute("up")

    def test_one_shot_registration(self):
        self.config["bootstrap"] = {"token":self.config.pop("token")}
        self.save()
        first = self.execute("prepare")
        self.assertIn("bootstrap", yaml.safe_load(first.file.read_text()))
        self.adapter.up = unittest.mock.Mock(side_effect=[ValueError("retry"), None])
        with self.assertRaisesRegex(ValueError,"retry"):
            self.execute("up")
        self.assertIn("bootstrap", yaml.safe_load(first.file.read_text()))
        installed = self.execute("up")
        self.assertNotIn("temporary", installed.record.read_text()+first.file.read_text())
        self.assertEqual(self.execute("up").state, installed.state)
        self.save()
        with self.assertRaisesRegex(ValueError, "已初始化"):
            self.execute("up")
        self.assertEqual(self.adapter.up.call_count, 2)

    def test_config_cleanup_interrupted(self):
        write = main.write
        def fail(path, data):
            if path.name=="config.yaml":
                raise OSError("interrupted")
            write(path, data)
        with patch.object(main, "write", fail), self.assertRaises(OSError):
            self.execute("up")
        state=json.loads((self.root/"runtime/state.json").read_text())
        self.assertIn("cleanup_pending",state)
        self.assertNotIn("temporary",str(state))
        ctx=self.execute("up")
        self.assertEqual(self.events.count("up"),1)
        self.assertNotIn("token",yaml.safe_load(ctx.file.read_text()))
        self.assertNotIn("cleanup_pending",ctx.state)

    def test_force_preserves_instance(self):
        installed=self.execute("up")
        with self.assertRaisesRegex(ValueError,"stop"):
            main.initialize(True)
        self.execute("stop")
        marker=installed.data/"keep"
        marker.write_text("untouched")
        installed.file.write_text("staged: changes")
        with patch.object(__import__("builtins"),"input", return_value="cancel"), self.assertRaises(ValueError):
            main.initialize(True)
        self.assertEqual(installed.file.read_text(),"staged: changes")
        with patch.object(__import__("builtins"),"input", return_value="FORCE"):
            main.initialize(True)
        self.assertEqual(yaml.safe_load(installed.file.read_text()),installed.state["installed_config"])
        self.assertEqual(marker.read_text(),"untouched")
        self.assertEqual(self.execute("up").state["status"], "running")
        self.assertEqual(self.events[-1], "start")

    def test_empty_only(self):
        cfg=self.root/"config.yaml"
        (self.root/"config.example.yaml").write_text("version: 1\nkind: management\ninstance: INSTANCE_UUID\n")
        with self.assertRaises(ValueError):
            main.initialize()
        cfg.unlink()
        data=self.root/"data"
        data.mkdir()
        main.initialize()
        a=yaml.safe_load(cfg.read_text())
        self.assertEqual(cfg.stat().st_mode & 0o777,0o600)
        with patch.object(__import__("builtins"),"input", return_value="FORCE"):
            main.initialize(True)
        self.assertEqual(yaml.safe_load(cfg.read_text()),a)

    def test_stopped_data_can_restore_metadata(self):
        first = self.execute("up")
        self.execute("stop")
        first.file.unlink()
        first.record.unlink()
        with patch.object(__import__("builtins"), "input", return_value="FORCE"):
            main.initialize(True)
        ctx = self.execute("up")
        self.assertEqual(ctx.state["identity"], first.state["identity"])
        self.assertFalse((first.data / ".cube-stopped.json").exists())
        self.assertEqual(self.events[-1], "start")

    def test_forced_adoption_and_restart(self):
        data = self.root / "data"
        data.mkdir()
        (data / "keep").write_text("preserved")
        with patch.object(__import__("builtins"), "input", return_value="FORCE"):
            main.initialize(True)
        previous = data.rename(self.root / "aside")
        data.mkdir()
        (data / "foreign").touch()
        with self.assertRaises(ValueError):
            self.execute("up")
        data.rename(self.root / "other")
        previous.rename(data)
        self.assertEqual(self.execute("up").state["status"], "running")
        self.assertFalse((self.root / "runtime/init.json").exists())
        self.assertEqual((data / "keep").read_text(), "preserved")
        self.assertEqual(self.execute("up").state["status"], "running")
        self.assertEqual(self.events.count("up"), 1)

    def test_forced_management_first_up(self):
        (self.root / "config.yaml").unlink()
        (self.root / "config.example.yaml").write_text(
            "version: 1\nkind: management\ninstance: INSTANCE_UUID\nportal: {}\nbmc: {enabled: false}\n")
        data = self.root / "data"
        data.mkdir()
        (data / "keep").touch()
        with patch.object(__import__("builtins"), "input", return_value="FORCE"):
            main.initialize(True)
        self.assertEqual(self.execute("up").state["status"], "running")
        self.assertTrue((data / "keep").exists())

    def test_bootstrap_management(self):
        self.config=dict(version=1,kind="management",instance=str(uuid.uuid4()),portal={},
                         bmc={"enabled":False},bootstrap=dict(admin_password="privatepass123456",
                         admin_email="test@school.example",crypto={"oidc":{"algorithm":"ES256"}}))
        self.save()
        ctx=self.execute("up")
        for value in ["privatepass123456","school.example","ES256","bootstrap"]:
            self.assertNotIn(value,ctx.record.read_text()+ctx.file.read_text())
        before=ctx.state["applied"]
        self.assertEqual(self.execute("up").state["applied"],before)
        self.assertEqual(self.events.count("up"),1)
