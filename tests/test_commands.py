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
