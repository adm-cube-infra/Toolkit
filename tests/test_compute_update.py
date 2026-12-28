"""Exercise node upgrades without using host credentials, networking or systemd."""

import json
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import compute


class UpdateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        for attr in ("BASE", "BINDINGS", "NODE", "TELEMETRY"):
            self.enterContext(patch.object(compute, attr, root / attr))
        for path in (compute.BASE, compute.BINDINGS):
            path.mkdir()
        uid = str(uuid.uuid4())
        for path in (compute.NODE, compute.BASE / "instance", compute.BINDINGS / "instance"):
            path.write_text(uid)
        for path in (compute.TELEMETRY, compute.BASE / "client"):
            path.write_text("a" * 64)
        for file in ("completed", "before.tgz", "watch", "stream"):
            (compute.BASE / file).touch()
        self.current = root / "install.py"
        self.old = 'recovery = "user"\n'
        self.current.write_text(self.old)
        self.pin = compute.digest(self.current)
        versions = {"Compute": "a" * 40, "Portal": "b" * 40}
        self.previous = dict(versions=dict(versions, Portal="c" * 40))
        config = dict(portal="https://portal.example.org", installer_sha256=self.pin)
        self.ctx = SimpleNamespace(
            instance=uid, action="up", data=root, state=dict(status="stopped", files={}),
            save=Mock(), target=dict(versions=versions), config=config,
            previous_config=config.copy(), source=Mock(return_value=root),
        )
        self.packed = compute.BASE / "cube-compute/join/install.py"
        self.packed.parent.mkdir(parents=True)
        self.enterContext(patch.object(compute, "ETC", []))
        self.enterContext(patch.object(compute, "local_check"))
        self.api = self.enterContext(patch.object(compute, "api"))
        self.system = self.enterContext(patch.object(compute, "system"))
        self.run = self.enterContext(patch.object(compute.sp, "run"))
        request = self.enterContext(patch.object(compute.urllib.request, "urlopen"))
        self.response = request.return_value.__enter__.return_value
        self.response.geturl.return_value = config["portal"] + "/join/install.py"
        self.trailer = compute.TRAILER + json.dumps(versions) + "\n"
        self.publish(self.old)

    def publish(self, body):
        self.script = body + self.trailer
        self.response.read.return_value = self.script.encode()
        self.packed.write_text(self.script)

    def apply(self, previous):
        compute.check(self.ctx)
        compute.preflight(self.ctx, previous)
        compute.update(self.ctx, previous)

    def test_cold_backup_excludes_host_private_keys_and_cache_archive(self):
        c = self.ctx
        for name in ("CA", "ADDRESS", "LABEL", "PUSH", "SSSD"):
            p = c.data / name
            p.touch()
            self.enterContext(patch.object(compute, name, p))
        for name in compute.CACHE:
            path = compute.BASE / name
            if not path.exists():
                path.touch()
        with patch.object(compute.sp, "check_output", return_value="inactive"):
            files = compute.backup_paths(c)
            self.assertNotIn(compute.BASE, files)
            self.assertNotIn(compute.BASE / "before.tgz", files)
            self.assertNotIn(compute.AUTH, files)
            self.assertIn(compute.BASE / "watch", files)
            (compute.BINDINGS / "undo").touch()
            with self.assertRaisesRegex(ValueError, "身份关联"):
                compute.backup_paths(c)
        with patch.object(compute.sp, "check_output", return_value="active"):
            with self.assertRaisesRegex(ValueError, "尚未停止"):
                compute.backup_paths(c)

    def test_recovery_must_confirm_identity_then_rebuild_and_resync(self):
        c = self.ctx
        c.state.update(recovery_pending=True, recovery_host="new", recover_collectors=True)
        verify = self.enterContext(patch.object(compute.host_identity, "verified", return_value="tampered"))
        with self.assertRaisesRegex(ValueError, "密钥再次变化"):
            compute.check(c)
        verify.return_value = "new"
        self.api.return_value = dict(management_host_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI" + "a" * 43)
        payload = c.data / "restore-node.json"
        payload.write_text(json.dumps(dict(config={"id": "c1"}, overrides={})))
        with patch.object(compute, "collect") as collect:
            self.api.side_effect = RuntimeError("invalid identity")
            with self.assertRaisesRegex(RuntimeError, "invalid identity"):
                compute.check(c)
            self.run.assert_not_called()
            self.api.side_effect = None
            compute.check(c)
            collect.side_effect = RuntimeError("offline")
            with self.assertRaisesRegex(RuntimeError, "offline"):
                compute.unchanged(c)
            self.assertTrue(c.state["recovery_pending"])
            self.assertTrue(payload.is_file())
            self.assertFalse((compute.BASE / "config.json").exists())
            collect.side_effect = None
            compute.unchanged(c)
            self.assertFalse(payload.exists())
            self.assertNotIn("recovery_pending", c.state)
            self.assertIn(["bash", "cube-compute/join/configure"], [call.args[0] for call in self.run.call_args_list])

    def test_version_change_reuses_credentials(self):
        self.ctx.state["collector_units"] = ["cube-stream-test.service"]
        self.apply(self.previous)
        self.api.assert_called_once_with(self.ctx, "identity")
        call = self.run.call_args_list[0]
        self.assertEqual(call.args[0], [
            "/usr/bin/python3", "-I", self.ctx.data / "update.py", "--instance", self.ctx.instance
        ])
        self.assertEqual(call.kwargs["stdin"], compute.sp.DEVNULL)
        self.assertTrue(call.kwargs["start_new_session"])
        self.system.assert_any_call("is-active", "--quiet", "cube-stream-test.service")
        self.assertEqual(self.current.read_text(), self.script)
        self.assertEqual(self.ctx.config["installer_sha256"], compute.digest(self.current))
        self.ctx.source.assert_not_called()

    def test_legacy_or_toolkit_only_change_skips_installer(self):
        self.apply({})
        self.ctx.previous_config = self.ctx.config.copy()
        self.apply(self.ctx.target)
        self.assertEqual([c.args[0][0] for c in self.run.call_args_list],
                         ["sshd", "visudo"] * 2)

    def test_explicit_reapply_for_unversioned_package(self):
        self.ctx.action = "upgrade"
        self.apply({})
        self.assertIn("-I", self.run.call_args_list[0].args[0])

    def test_changed_login_config_rejected_before_installer(self):
        with patch.object(compute, "ETC", [str(self.current)]):
            self.ctx.state["files"] = {str(self.current): None}
            with self.assertRaisesRegex(ValueError, "登录配置"):
                self.apply(self.previous)
        self.run.assert_not_called()

    def test_unchanged_does_not_fetch_installer(self):
        compute.check(self.ctx)
        compute.unchanged(self.ctx)
        self.api.assert_called_once_with(self.ctx, "identity")
        self.response.read.assert_not_called()
        self.system.assert_any_call("is-active", "--quiet", "sssd")

    def test_credential_mismatch_or_missing_marker(self):
        compute.TELEMETRY.write_text("c" * 64)
        with self.assertRaisesRegex(ValueError, "凭据"):
            compute.check(self.ctx)
        (compute.BINDINGS / "instance").unlink()
        with self.assertRaisesRegex(ValueError, "UUID"):
            compute.check(self.ctx)
        self.api.assert_not_called()

    def test_pin_and_version_preflight(self):
        with self.assertRaisesRegex(ValueError, "摘要"):
            compute.download(self.ctx)
        self.response.read.return_value = self.script.replace("a" * 40, "f" * 40).encode()
        with self.assertRaisesRegex(ValueError, "版本"):
            self.apply(self.previous)
        self.run.assert_not_called()

    def test_compare_changed_installer_with_locked_source(self):
        source = self.ctx.data / "join/install.py"
        source.parent.mkdir()
        source.write_text(self.old + 'endpoint = "https://portal-test.internal.example.org/join/"\n')
        body = 'recovery = "admin"\nendpoint = "https://portal.example.org/join/"\n'
        self.publish(body + "print(1)\n")
        with self.assertRaisesRegex(ValueError, "源码"):
            self.apply(self.previous)
        self.run.assert_not_called()
        self.publish(body)
        self.apply(self.previous)
        self.assertEqual(self.current.read_text(), self.script)

    def test_pack_mismatch_does_not_commit(self):
        self.packed.write_text(self.old)
        with self.assertRaisesRegex(ValueError, "接入包"):
            self.apply(self.previous)
        self.assertEqual(self.ctx.config["installer_sha256"], self.pin)
        self.assertEqual(self.current.read_text(), self.old)
        self.system.assert_not_called()

    def test_health_retry_does_not_repeat_install(self):
        self.system.side_effect = RuntimeError("inactive")
        with self.assertRaisesRegex(RuntimeError, "inactive"):
            self.apply(self.previous)
        self.assertEqual(self.ctx.config["installer_sha256"], self.pin)
        self.assertEqual(self.current.read_text(), self.old)
        self.system.side_effect = None
        self.apply(self.previous)
        self.assertNotIn("applied_installer", self.ctx.state)
        self.assertEqual(sum("-I" in c.args[0] for c in self.run.call_args_list), 1)
