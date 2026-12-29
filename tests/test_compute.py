"""Check collector isolation and deployment identity without a machine or credentials."""

from pathlib import Path
from types import SimpleNamespace
import tempfile
import json
import unittest
from unittest.mock import patch, Mock
import uuid
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import compute


class ComputeTest(unittest.TestCase):
    def test_adopted_home_and_shell_round_trip(self):
        rows = ("aa@cube::1001:1001::/data/home/aa:/usr/bin/bash:\n"
                "bb@cube::1002:1002::/home/bb:/bin/zsh:\n"
                "cc@cube::22001:22001::/home/cube-cc-22001::\n")
        with patch.object(compute.sp, "check_output", return_value=rows):
            saved = compute.overrides()
            self.assertEqual(saved["aa"], ["1001", "1001", "/data/home/aa", "/usr/bin/bash"])
            self.assertEqual(saved["cc"], ["22001", "22001", "/home/cube-cc-22001"])
            compute.restore_overrides(saved)
            commands = [c.args[0] for c in compute.sp.run.call_args_list
                        if c.args[0][0] == "sss_override"]
            self.assertEqual(commands[0][-2:], ["-s", "/usr/bin/bash"])
            self.assertEqual(commands[1][-2:], ["-s", "/bin/zsh"])
            self.assertNotIn("-s", commands[2])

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

    def test_restore_recreates_collector_units_for_new_toolkit_root(self):
        c = self.ctx
        old = self.folder / "old"
        tree = self.folder / "extracted"
        site = self.site()
        instance = site["instance"]
        mapped = self.folder / "host"
        mapped.mkdir()
        (mapped / "etc").mkdir()
        (mapped / "etc/passwd").write_text("root:x:0:0::/root:/bin/bash\n")
        for name in ("BASE", "NODE", "BINDINGS", "LABEL", "PUSH", "TELEMETRY", "CA", "ADDRESS", "SSSD", "AUTH"):
            self.enterContext(patch.object(compute, name, mapped / name))
        c.data = self.folder / "restored/data"
        c.runtime = self.folder / "restored/runtime"
        c.runtime.mkdir(parents=True)
        c.restore_data = tree / "data"
        self.enterContext(patch.object(compute, "ETC", []))
        self.enterContext(patch.object(compute.host_identity, "confirm", return_value="fresh"))
        self.enterContext(patch.object(compute, "local_bindings", return_value={}))
        self.enterContext(patch.object(compute, "Path", side_effect=lambda path:
                                       mapped / str(path).lstrip("/") if str(path).startswith("/") else Path(path)))
        c.restore_metadata = dict(host_key="pin", linkkey="test", local={}, overrides={})
        c.state = dict(status="stopped", collector_units=[f"cube-collect-{instance}.service"])
        def saved(path, text):
            out = tree / path.relative_to("/")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text)
        for name in compute.CACHE:
            if name not in ("cube-compute", "bindings"):
                saved(compute.BASE / name, "sample")
        for path in (compute.NODE, compute.BASE / "instance", compute.BINDINGS / "instance"):
            saved(path, c.instance)
        for path in (compute.BASE / "client", compute.TELEMETRY):
            saved(path, "a" * 64)
        for path in (compute.CA, compute.ADDRESS, compute.PUSH / "tunnel.sha"):
            saved(path, "example")
        saved(compute.PUSH / "node", "1")
        saved(compute.LABEL, "c1")
        saved(compute.PUSH / "hosts", "management.example.org " + site["host_key"])
        saved(compute.SSSD, "ldap_default_authtok = sample")
        saved(compute.BASE / "bindings/node.py", "sample")
        saved(compute.BASE / "cube-compute/join/forward.service",
              (self.folder / "compute/cube-compute/join/forward.service").read_text())
        spool = Path(instance) / "state/spool"
        (c.restore_data / spool).parent.mkdir(parents=True)
        (c.restore_data / spool).write_text("unpublished")
        (c.restore_data / "install.py").write_text('recovery = "root"')
        c.config = dict(installer_sha256=compute.digest(c.restore_data / "install.py"))
        compute.restore_check(c, old, tree)
        self.assertFalse(compute.BASE.exists())
        c.restore_data.rename(c.data)

        def simulate_tar(cmd, **kw):
            if cmd[0] == "tar":
                cmd[2].touch()
        with patch.object(compute.sp, "run", side_effect=simulate_tar):
            compute.restore(c, old, tree)
        self.assertTrue(c.state["recovery_pending"])
        self.assertFalse((compute.PUSH / "tunnel.sha").exists())
        self.assertEqual(list(compute.UNITS.iterdir()), [])
        self.assertEqual(json.loads((c.data / "restore-node.json").read_bytes())["config"]["id"], "c1")
        c.recovery_management = site["host_key"]
        with patch.object(compute, "api", return_value=dict(id="c1", collectors=[site])):
            compute.unchanged(c)
        self.assertEqual((c.data / spool).read_text(), "unpublished")
        self.assertEqual((c.data / instance / "password").read_text(), site["collector"])
        self.assertIn(str(c.data / instance), (c.data / instance / "env").read_text())
        self.assertEqual(len(c.state["collector_units"]), 2)
        for unit in c.state["collector_units"]:
            body = (compute.UNITS / unit).read_text()
            self.assertIn(str(c.data / instance), body)
            self.assertNotIn(site["collector"], body)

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
