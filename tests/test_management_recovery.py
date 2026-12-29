"""Exercise management recovery without root, network, Docker or a live SSH daemon."""

import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import management as m
import management_recovery as recovery


class ManagementRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stage = self.root / "stage"
        self.data = self.stage / "data"
        self.lab = self.data / "lab"
        self.lab.mkdir(parents=True)
        self.system = self.root / "system"
        self.system.mkdir()
        self.enterContext(patch.object(m, "SYSTEMD", self.system))
        self.enterContext(patch.object(m, "NGINX", self.system / "nginx"))
        self.enterContext(patch.object(m, "LAB", self.system / "root/lab"))
        self.enterContext(patch.object(m, "PG_CONF", self.system / "pg"))
        self.enterContext(patch.object(m, "CA", self.system / "ca.crt"))
        ids = {name: str(uuid4()) for name in ("management", "sso", "portal")}
        cfg = dict(tls=dict(certificate="/outside/fullchain", private_key="/outside/key"),
                   bmc=dict(enabled=False), smtp=dict(mode="server"))
        self.state = dict(management_ready=True, core_ids=ids, status="stopped", pg_version="17",
                          sites={}, compose_hashes={}, managed_units={"cube-policy.service": None})
        self.ctx = SimpleNamespace(
            instance=ids["management"], data=self.root / "new/data", state=self.state, config=cfg,
            restore_metadata=dict(accounts={name: [i, i] for i, name in enumerate(recovery.SERVICE_USERS, 1)},
                                  host_key="ssh-ed25519 OLD", watch=[]),
            restore_data=self.data,
        )
        (self.lab / "web.key").symlink_to(cfg["tls"]["private_key"])
        (self.lab / "web.crt").symlink_to(cfg["tls"]["certificate"])

    def test_mount_path_and_replacement(self):
        self.ctx.data.mkdir(parents=True, mode=0o700)
        pg = self.ctx.data / "portal-pg"
        pg.mkdir()
        self.enterContext(patch.object(m, "PG_MOUNT", pg))
        for p, text in m.pg_files(self.ctx, "17").items():
            p.parent.mkdir(exist_ok=True)
            p.write_text(text)
        m.verify_pg_mount(self.ctx)
        self.assertIn("What=" + str(pg), (self.system / m.PG_MOUNT_UNIT).read_text())
        self.assertEqual(self.ctx.data.stat().st_mode & 0o777, 0o700)
        (pg / "db").symlink_to(self.root)
        with self.assertRaisesRegex(RuntimeError, "挂载归属"):
            m.verify_pg_mount(self.ctx)
        (pg / "db").unlink()
        (self.system / m.PG_MOUNT_UNIT).write_text("What=/tmp")
        with self.assertRaisesRegex(RuntimeError, "挂载配置"):
            m.verify_pg_mount(self.ctx)

    def test_reject_embedded_keys(self):
        recovery.check_keys(self.ctx, self.data)
        with tarfile.open(self.lab / "m-ssh-before.tar", "w") as tar:
            tar.addfile(tarfile.TarInfo("etc/ssh/ssh_host_ed25519_key"), io.BytesIO(b""))
        with self.assertRaisesRegex(RuntimeError, "主机私钥"):
            recovery.check_keys(self.ctx, self.data)
        (self.lab / "web.key").unlink()
        (self.lab / "web.key").write_text("not-an-external-reference")
        with self.assertRaisesRegex(RuntimeError, "外部凭据"):
            recovery.check_keys(self.ctx, self.data)

    def test_reject_running_radius(self):
        self.ctx.config["bmc"]["enabled"] = True
        with patch.object(m, "run", side_effect=["inactive", *(["false"] * 4), "true"]), \
             patch.object(m, "radius_name", return_value="radius"), \
             self.assertRaisesRegex(RuntimeError, "RADIUS"):
            m.assert_databases_stopped(self.ctx)

    def test_reject_in_progress_socket_requests(self):
        self.state["managed_units"]["cube-cert@.service"] = "digest"
        with patch.object(m, "run", side_effect=["inactive", *(["false"] * 4), "cube-cert@1.service"]) as cmd, \
             self.assertRaisesRegex(RuntimeError, "请求未结束"):
            m.assert_databases_stopped(self.ctx)
        self.assertIn("cube-cert@*.service", cmd.call_args.args)
        self.assertIn("cube-policy.service", cmd.call_args.args)

    def test_remap_no_symlink_traversal(self):
        target = self.root / "untouched"
        target.mkdir()
        (target / "secret").touch()
        link = self.lab / "external"
        link.symlink_to(target)
        with patch.object(os, "chown") as chown:
            recovery.remap(self.lab, {"pg": [os.getuid(), os.getgid()]}, {"pg": [110, 120]})
            chown.assert_any_call(link, 110, 120, follow_symlinks=False)
            self.assertTrue(all(x.args[0].is_relative_to(self.lab) for x in chown.call_args_list))

    def make_stage(self):
        ids = self.state["core_ids"]
        items = {
            "lab/.instance": self.ctx.instance, "portal-pg/db/PG_VERSION": "17",
            "lab/auth/cube-instance.json": json.dumps(dict(instance=ids["sso"], key="42"*32)),
            "lab/guard/installation.key": "1"*32,
            "lab/cube-portal/instance.json": json.dumps({k: ids[k] for k in ("portal", "management")}),
        }
        for f in ("lab/auth/.env", "lab/auth/database/PG_VERSION", "lab/ldap/ldap.env", "lab/reader",
                  "lab/auth/compose.yaml", "lab/ldap/compose.yaml", "lab/ca.crt", "lab/ca.key",
                  "lab/tls.key", "lab/tls.crt", "lab/guard/config", "lab/guard/portal", "lab/guard/posix",
                  "lab/guard/mail-key", "lab/guard/slo-console", "lab/guard/edge/sender",
                  "lab/auth/database/global/pg_control", "portal-pg/db/global/pg_control"):
            items[f] = "content"
        if self.state.get("pg_container"):
            items = {k.replace("portal-pg/db/", "portal-pg/db/18/docker/").replace(
                     "lab/auth/database/", "lab/auth/database/18/docker/"): v for k,v in items.items()}
            items["portal-pg/db/18/docker/PG_VERSION"] = "18"
            items["lab/auth/database/18/docker/PG_VERSION"] = "18"
            items["lab/cube-portal-pg/compose.yaml"] = "services: {}"
        for name, value in items.items():
            path = self.data / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)
        for path in recovery.paths(self.ctx):
            staged = recovery.staged(self.stage, path)
            staged.parent.mkdir(parents=True, exist_ok=True)
            staged.write_text(path.name)
        for name in self.state["managed_units"]:
            self.state["managed_units"][name] = m.digest(recovery.staged(self.stage, m.SYSTEMD / name))
        for name in m.SITES:
            self.state["sites"][name] = m.digest(recovery.staged(self.stage, m.NGINX / name))
        for project, folder in m.projects(self.ctx):
            self.state["compose_hashes"][str(folder / "compose.yaml")] = m.digest(self.lab / project / "compose.yaml")
        self.enterContext(patch.object(m, "check_environment"))
        self.enterContext(patch.object(m, "empty_host"))
        self.enterContext(patch.object(recovery.host_identity, "verified", return_value="ssh-ed25519 NEW"))
        self.enterContext(patch.object(recovery.host_identity, "confirm", return_value="ssh-ed25519 NEW"))

    def test_wrong_sso_major_rejected_before_restore(self):
        self.state.update(pg_container=True, pg_version="18")
        self.make_stage()
        (self.lab / "auth/database/18/docker/PG_VERSION").write_text("16")
        with self.assertRaisesRegex(RuntimeError, "SSO 数据库主版本"):
            m.restore_check(self.ctx, Path("/root/old"), self.stage)
        self.assertFalse(self.ctx.data.exists())

    def test_check_staged_read_only(self):
        self.make_stage()
        # Avoid relying on whether this test machine itself runs Cube.
        own_paths = [p for p in recovery.paths(self.ctx) if p.is_relative_to(self.system)]
        self.enterContext(patch.object(recovery, "paths", return_value=own_paths))
        m.restore_check(self.ctx, Path("/root/old"), self.stage)
        self.assertFalse(self.ctx.data.exists())
        self.assertEqual(list(self.system.iterdir()), [])
        (self.lab / "guard/installation.key").write_text("short")
        with self.assertRaisesRegex(RuntimeError, "安装密钥"):
            m.restore_check(self.ctx, Path("/root/old"), self.stage)

    def test_reject_another_key_after_restore(self):
        self.state.update(recovery_pending=True, host_key="ssh-ed25519 NEW")
        with patch.object(recovery.host_identity, "verified", return_value="ssh-ed25519 CHANGED"), \
             self.assertRaisesRegex(RuntimeError, "SSH 主机密钥已变化"):
            m.verify(self.ctx)

    def test_rebuild_relocated_root_keeps_services_stopped(self):
        self.state.update(pg_container=True, pg_version="18")
        self.make_stage()
        cfg = self.ctx.config
        cfg.update(site=dict(management_ip="192.0.2.10", internal_domain="example.com", host_suffix="",
                             external_domain="example.org"), portal=dict(enrollment_network="192.0.2.0/24"))
        self.enterContext(patch.object(m, "prepare"))
        self.enterContext(patch.object(recovery.pg, "users"))
        self.enterContext(patch.object(recovery.pg, "config"))
        self.enterContext(patch.object(m, "ldap_net", return_value="172.23.0.0/16"))
        self.enterContext(patch.object(recovery, "metadata", return_value=self.ctx.restore_metadata))
        compose = self.enterContext(patch.object(m, "compose"))
        stopped = self.enterContext(patch.object(m, "assert_databases_stopped"))
        self.enterContext(patch.object(m, "verify"))
        own_paths = [p for p in recovery.paths(self.ctx) if p.is_relative_to(self.system)]
        self.enterContext(patch.object(recovery, "paths", return_value=own_paths))
        def isolated_run(*args):
            if args[0] in ("cp", "install"):
                self.assertTrue(args[-1].is_relative_to(self.system))
                m.run(*args)
            elif args[0] == "systemctl":
                self.assertEqual(args[1], "daemon-reload")
        self.enterContext(patch.object(recovery, "run", side_effect=isolated_run))
        m.LAB.parent.mkdir()
        (self.lab / "ssh-before").mkdir()
        self.ctx.data.parent.mkdir()
        self.data.rename(self.ctx.data)
        m.restore(self.ctx, Path("/root/old"), self.stage)
        self.assertEqual(self.state["status"], "stopped")
        self.assertTrue(self.state["recovery_pending"])
        self.assertEqual(self.state["host_key"], "ssh-ed25519 NEW")
        self.assertFalse(m.PG_CONF.exists())
        self.assertEqual(m.LAB.resolve(), self.ctx.data / "lab")
        self.assertFalse((m.LAB / "ssh-before").exists())
        self.assertIn("172.23.0.0/16", (m.NGINX / "internal.conf").read_text())
        self.assertEqual(compose.call_count, 3)
        self.assertTrue(all(c.args[-1] == "create" for c in compose.call_args_list))
        stopped.assert_called_once_with(self.ctx)

    def test_wrong_host_or_dirty_archive(self):
        self.make_stage()
        self.ctx.restore_host_key = "ssh-ed25519 NEW"
        with patch.object(recovery.host_identity, "verified", return_value="ssh-ed25519 CHANGED"), \
             self.assertRaisesRegex(RuntimeError, "SSH"):
            m.restore_check(self.ctx, Path("/root/old"), self.stage)
        (self.lab / "auth/database/postmaster.pid").write_text("123")
        with self.assertRaisesRegex(RuntimeError, "冷备份"):
            m.restore_check(self.ctx, Path("/root/old"), self.stage)


if __name__ == "__main__":
    unittest.main()
