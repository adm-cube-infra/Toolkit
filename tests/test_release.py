"""Upgrades must never claim a new identity or mark an incomplete release applied."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import main
import management_update as management
import migrate
import release
import test_commands


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.case = test_commands.CommandTest()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.events = self.case.events
        self.case.adapter.update = lambda ctx, old: self.events.append("updated")
        self.case.adapter.unchanged = lambda ctx: self.events.append("unchanged")
        self.initial = self.case.execute("up")
        self.events.clear()

    def change(self, repo):
        path = self.case.root / "versions.lock"
        old = release.pins(self.case.root)[repo]
        path.write_text(path.read_text().replace(old, "1"*40))

    def test_irrelevant(self):
        self.change("AI")
        self.case.execute("up")
        self.assertEqual(self.events, ["check", "unchanged"])
        self.assertFalse((self.case.root / "backups").exists())

    def test_source_change(self):
        self.change("Usage")
        before = self.initial.record.read_bytes()
        self.case.execute("plan")
        self.assertEqual(self.initial.record.read_bytes(), before)
        self.case.execute("up")
        self.assertEqual(self.events, ["check", "check", "updated"])
        self.case.execute("up")
        self.assertEqual(self.events[-1], "unchanged")
        self.assertEqual(len(list((self.case.root / "backups").glob("*.tar"))), 0)

    def test_no_token(self):
        self.assertNotIn("temporary", self.initial.record.read_text())
        self.case.save()
        with self.assertRaisesRegex(ValueError, "令牌"):
            self.case.execute("up")
        self.assertNotIn("stop",self.events)

    def test_failed_release_retry(self):
        self.change("Portal")
        old = self.initial.state["applied"]
        with patch.object(self.case.adapter, "update", side_effect=RuntimeError("failed")):
            with self.assertRaisesRegex(RuntimeError, "failed"):
                self.case.execute("up")
        self.assertEqual(json.loads(self.initial.record.read_text())["applied"], old)
        after = self.case.execute("up")
        self.assertNotEqual(after.state["applied"], old)

    def test_preflight_before_downtime(self):
        self.change("Portal")
        self.case.adapter.preflight = MagicMock(side_effect=ValueError("conflict"))
        with self.assertRaisesRegex(ValueError,"conflict"):
            self.case.execute("up")
        self.assertEqual(self.events, ["check"])

    def test_cert_change_in_place(self):
        cert = self.case.root / "cert"
        cert.write_text("one")
        self.case.config.pop("token")
        self.case.config["tls"] = {"certificate": str(cert)}
        self.case.save()
        self.case.execute("up")
        cert.write_text("two")
        self.case.execute("up")
        self.assertEqual(self.events.count("updated"), 1)


class ManagementReleaseTest(unittest.TestCase):
    def test_migration_prefix(self):
        db = MagicMock()
        db.execute.return_value.fetchall.return_value = [("01","a")]
        migrate.apply_sql(db,[("01","a","first"),("02","b","second")])
        self.assertNotIn(("first",), [call.args for call in db.execute.call_args_list])
        db.execute.assert_any_call("second")
        for invalid in ([],[("01","edited","first")],[("00","a","earlier")]):
            with self.assertRaises(ValueError):
                migrate.apply_sql(db,invalid)

    def test_atomic_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "migrations/portal"
            folder.mkdir(parents=True)
            for code in ("COMMIT;", "ROLLBACK;", "\\include other.sql"):
                (folder / "0001_probe.sql").write_text(code)
                with self.assertRaises(RuntimeError):
                    list(management.patches(root))

    def test_local_config(self):
        prior = {"versions":{"SSO":"aa"}, "files":{}, "config":"one"}
        ctx = SimpleNamespace(action="up",state={"status":"running"},
                              config={"smtp":"next"},previous_config={"smtp":"old"},
                              target=dict(prior,config="two"))
        self.assertTrue(management.local_config_only(ctx, prior))
        ctx.target["versions"] = {"SSO":"bb"}
        self.assertFalse(management.local_config_only(ctx, prior))

    def test_ssh_password_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            config = base / "sshd"
            config.write_text("original")
            files = {str(config): management.m.digest(config)}
            ctx = SimpleNamespace(state={"ssh_files": files})
            undo = management.Undo(base)
            with patch.object(management, "SSHD_PAM", config), patch.object(
                management, "run", side_effect=lambda *args: config.write_text("updated")
            ) as run:
                config.write_text("custom")
                with self.assertRaises(RuntimeError):
                    management.ssh_password_policy(ctx, base, undo)
                run.assert_not_called()
                config.write_text("original")
                management.ssh_password_policy(ctx, base, undo)
                run.assert_called_once_with("python3", "-I", base / "cube-portal/management/ssh/password_policy.py")
                self.assertEqual(files[str(config)], management.m.digest(config))
                undo.restore()
                self.assertEqual(config.read_text(), "original")

    def test_ldap_family_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            config = base / "sssd.conf"
            original = ("[domain/other]\nlookup_family_order = ipv6_only\n"
                        "[domain/cube]\nldap_default_authtok = preserve\n[nss]\n")
            config.write_text(original)
            config.chmod(0o640)
            undo = management.Undo(base)
            with patch.object(management, "SSSD", config):
                management.ldap_ipv4(undo)
                management.ldap_ipv4(undo)
                self.assertEqual(config.read_text(), original.replace(
                    "[domain/cube]\n", "[domain/cube]\nlookup_family_order = ipv4_only\n"))
                self.assertEqual(config.stat().st_mode & 0o777, 0o640)
                undo.restore()
                self.assertEqual(config.read_text(), original)
                custom = original.replace("[domain/cube]", "[domain/cube]\nlookup_family_order = ipv6_first")
                config.write_text(custom)
                with self.assertRaises(RuntimeError):
                    management.ldap_ipv4(undo)
                self.assertEqual(config.read_text(), custom)

    def test_undo(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            old, new = base/"old", base/"new"
            old.write_text("one")
            new.write_text("two")
            link = base/"link"
            link.symlink_to(old)
            undo = management.Undo(base)
            undo.keep(old)
            undo.keep(link)
            undo.keep(base/"added")
            old.write_text("three")
            link.unlink()
            link.symlink_to(new)
            (base/"added").touch()
            undo.restore()
            self.assertEqual(link.read_text(),"one")
            self.assertFalse((base/"added").exists())
