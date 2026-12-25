"""Release selection is independent from per-instance restarts."""
import json
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import distribution as d
import test_commands


class VersionTests(unittest.TestCase):
    def test_channels(self):
        tags = ["v1.2.0", "v1.12.0", "v2.0.0-rc.9", "v2.0.0-rc.10", "main"]
        self.assertEqual(d.candidate(tags, "latest"), "v2.0.0-rc.10")
        self.assertEqual(d.candidate(tags, "stable"), "v1.12.0")
        self.assertEqual(d.candidate(tags, "v1.2.0"), "v1.2.0")
        self.assertEqual(d.candidate(tags + ["v2.0.0"], "latest"), "v2.0.0")
        with self.assertRaises(ValueError):
            d.candidate(["v1.0.0-rc.1"], "stable")

    def test_invalid(self):
        for tag in ("v1", "v1.2.03", "abc", "-f", "v1.0.0-rc.0", "v1.1.1^{}"):
            with self.assertRaises(ValueError):
                d.candidate([tag], tag)
        with self.assertRaises(ValueError):
            d.verify(b"unsigned", "v0.1.0", b"")
        with self.assertRaises(ValueError):
            d.verify(b"object a\ntype commit\ntag v1.0.0\n-----BEGIN PGP SIGNATURE-----", "v2.0.0", b"")

    def test_only_mark_success_and_never_restart_for_metadata(self):
        c = test_commands.CommandTest()
        c.setUp()
        self.addCleanup(c.doCleanups)
        v = c.root / "version"
        v.write_text("v1.0.0")
        ctx = c.execute("up")
        v.write_text("v1.1.0")
        c.execute("plan")
        self.assertEqual(json.loads(ctx.record.read_text())["distribution"]["version"], "v1.0.0")
        with patch.object(c.adapter, "lifecycle", side_effect=RuntimeError("offline")):
            with self.assertRaises(RuntimeError):
                c.execute("up")
        self.assertEqual(json.loads(ctx.record.read_text())["distribution"]["version"], "v1.0.0")
        self.assertEqual(c.execute("up").state["distribution"]["version"], "v1.1.0")
        self.assertNotIn("stop", c.events)
        v.write_text("v1.0.0")
        with self.assertRaises(ValueError):
            c.execute("up")
