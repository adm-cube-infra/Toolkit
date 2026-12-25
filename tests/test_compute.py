"""Check collector isolation and deployment identity without a machine or credentials."""

from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch, Mock
import uuid
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import compute


class ComputeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.ctx = SimpleNamespace(
            data=self.folder,
            runtime=self.folder,
            instance=str(uuid.uuid4()),
            state={},
            save=Mock(),
            source=lambda name: self.folder / "Usage",
        )
        for name, p in [
            ("BASE", self.folder / "compute"),
            ("UNITS", self.folder / "units"),
        ]:
            p.mkdir()
            change = patch.object(compute, name, p)
            change.start()
            self.addCleanup(change.stop)
        for mock in (
            patch.object(compute, "local_check"),
            patch.object(compute, "system"),
            patch.object(compute.sp, "run"),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        (self.folder / "Usage/deploy/systemd").mkdir(parents=True)
        (self.folder / "Usage/adm_accounting").mkdir()
        (self.folder / "Usage/deploy/collector.toml").write_text(
            "discover_active_uids = false\n"
        )
        (self.folder / "Usage/deploy/systemd/accounting-collector.service").write_text(
            "EnvironmentFile=/etc/adm-accounting/collector.env\n"
        )
        path = compute.BASE / "cube-compute/join/forward.service"
        path.parent.mkdir(parents=True)
        path.write_text(
            "ExecStart=/bin/bash -c '/usr/bin/ssh -p 22 -o BatchMode=yes -o UserKnownHostsFile=/etc/adm-accounting/hosts -i /etc/adm-accounting/stream -L 127.0.0.1:14336:127.0.0.1:14338 CUSER@management.example.org'\n"
        )

    def site(self):
        key = str(uuid.uuid4())
        return dict(
            instance=key,
            host="usage.example.org",
            port=22,
            user="cu" + key.replace("-", "")[:16] + "c1",
            host_key="ssh-ed25519 " + "A" * 68,
            db_port=19999,
            collector=uuid.uuid4().hex * 2,
        )

    def sync(self, sites):
        with patch.object(compute, "api", return_value=dict(id="c1", collectors=sites)):
            compute.collect(self.ctx)

    def test_independent_sources(self):
        a, b = self.site(), self.site()
        self.sync([a, b])
        self.assertEqual(len(self.ctx.state["collector_units"]), 4)
        for row in (a, b):
            key = row["instance"]
            unit = (compute.UNITS / ("cube-stream-" + key + ".service")).read_text()
            self.assertIn(row["user"] + "@" + row["host"], unit)
            self.assertNotIn("CUSER", unit)
            self.assertNotIn(row["collector"], unit)
            self.assertEqual(
                (self.folder / key / "password").read_text(), row["collector"]
            )
        self.sync([b])
        self.assertEqual(len(self.ctx.state["collector_units"]), 2)
        self.assertTrue((self.folder / a["instance"] / "state").exists())
        self.sync([])
        self.assertEqual(list(compute.UNITS.iterdir()), [])

    def test_account_restore_checks_both_files(self):
        target = self.folder / "common-account"
        orig = "prior\n"
        managed = "managed\n"
        target.write_text(managed)
        saved = self.folder / "installed-account"
        saved.write_text(managed)
        before = self.folder / "before/pam.d/common-account"
        before.parent.mkdir(parents=True)
        before.write_text(orig)
        with patch.object(compute, "ACCOUNT", "pam.d/common-account"), patch.object(
            compute, "Path", side_effect=lambda arg: self.folder / "etc" if arg == "/etc" else Path(arg)
        ):
            self.ctx.state["files"] = {compute.ACCOUNT: compute.digest(target)}
            target = self.folder / "etc/pam.d/common-account"
            target.parent.mkdir(parents=True)
            target.write_text("admin change")
            with self.assertRaises(ValueError):
                compute.restore_account(self.ctx)
            self.assertEqual(target.read_text(), "admin change")
            target.write_text(orig)
            saved.write_text("replaced")
            with self.assertRaises(ValueError):
                compute.restore_account(self.ctx)
            saved.write_text(managed)
            compute.restore_account(self.ctx)
            self.assertEqual(target.read_text(), managed)
            compute.restore_account(self.ctx)

    def test_invalid_target(self):
        a = self.site()
        a["host"] = "-bad host"
        with self.assertRaises(ValueError):
            self.sync([a])
        self.assertEqual(list(compute.UNITS.iterdir()), [])

    def test_no_takeover(self):
        a = self.site()
        file = compute.UNITS / ("cube-stream-" + a["instance"] + ".service")
        file.write_text("foreign")
        with self.assertRaises(ValueError):
            self.sync([a])
        self.assertEqual(file.read_text(), "foreign")
