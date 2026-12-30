"""Rootless management regression tests. No Docker, certificate or network needed."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import main
import management as m
import management_pg as pg
from management_update import Undo


class ManagementTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.lab = self.data / "lab"
        self.lab.mkdir()
        self.link = self.data / "entry"
        self.link.symlink_to(self.lab)
        self.enterContext(patch.object(m, "LAB", self.link))
        cfg = yaml.safe_load((ROOT / "config.example.yaml").read_text())
        cfg["instance"] = str(uuid4())
        self.ctx = SimpleNamespace(
            config=cfg, data=self.data, instance=cfg["instance"], state={"core_ids": {"sso": str(uuid4())}}, save=Mock()
        )

    def test_pg_isolated_peer_mapping_and_version(self):
        self.ctx.root = ROOT
        self.ctx.state["core_ids"]["portal"] = str(uuid4())
        self.ctx.state.update(pg_version="18", pg_container=True)
        users = {name: SimpleNamespace(pw_uid=i, pw_gid=i)
                 for i, name in enumerate(("postgres", *pg.ROLES), 20)}
        with (patch.object(pg, "SOCKET", self.data / "socket"),
              patch.object(pg, "users", return_value=users),
              patch.object(pg.pwd, "getpwnam", side_effect=users.__getitem__),
              patch.object(pg.os, "chown")):
            pg.config(self.ctx)
            db = yaml.safe_load((pg.folder(self.ctx)/"compose.yaml").read_text())["services"]["portal-pg"]
            self.assertEqual(db["environment"]["TZ"], "Asia/Shanghai")
            self.assertIn("-c timezone=Asia/Shanghai", db["entrypoint"][-1])
            self.assertIn("-c log_timezone=Asia/Shanghai", db["entrypoint"][-1])
            self.assertEqual(db["network_mode"], "none")
            self.assertNotIn("ports", db)
            self.assertIn(f"{pg.portal(self.ctx)}:/var/lib/postgresql", db["volumes"])
            self.assertIn("--auth-local=peer", db["entrypoint"][-1])
            self.assertTrue(db["image"].startswith("postgres:18."))
            for path in (pg.portal(self.ctx), pg.auth(self.ctx)):
                (path/pg.SUFFIX).mkdir(parents=True)
                (path/pg.SUFFIX/"PG_VERSION").write_text("18")
            pg.check(self.ctx)
            users["cube-check"].pw_uid += 100
            with self.assertRaisesRegex(RuntimeError, "映射"):
                pg.check(self.ctx)
            (pg.auth(self.ctx)/pg.SUFFIX/"PG_VERSION").write_text("16")
            with self.assertRaisesRegex(RuntimeError, "主版本"):
                pg.check(self.ctx)

    def test_conversion_can_restore_both_stopped_clusters(self):
        self.ctx.runtime = self.data
        self.ctx.state.update(pg_version="17", management_dirs={},
                              core_ids={"sso": str(uuid4()), "portal": str(uuid4())})
        self.enterContext(patch.object(m, "PG_CONF", self.data / "pg-conf"))
        self.enterContext(patch.object(m, "SYSTEMD", self.data / "systemd"))
        self.enterContext(patch.object(pg, "SOCKET", self.data / "socket"))
        for name in ("run", "assert_databases_stopped", "compose"):
            self.enterContext(patch.object(m, name))
        self.enterContext(patch.object(pg, "transfer"))
        self.enterContext(patch.object(pg, "config"))
        link = m.SYSTEMD / "multi-user.target.wants" / m.PG_MOUNT_UNIT
        link.parent.mkdir(parents=True)
        link.symlink_to(m.SYSTEMD / m.PG_MOUNT_UNIT)
        for folder, old in ((pg.portal(self.ctx), "17"), (pg.auth(self.ctx), "16")):
            folder.mkdir(parents=True)
            (folder / "PG_VERSION").write_text(old)
        upgrade = pg.Upgrade(self.ctx)
        upgrade.old_start.parent.mkdir(parents=True)
        upgrade.old_start.write_text("auto")
        undo = Undo(upgrade.work)
        upgrade.dump(undo)
        self.assertTrue(pg.auth(self.ctx).stat().st_mode & 0o001)
        self.assertFalse(link.is_symlink())
        self.assertEqual(upgrade.old_start.read_text().strip(), "manual")
        (pg.auth(self.ctx) / "PG_VERSION").write_text("18")
        upgrade.rollback()
        undo.restore()
        self.assertEqual((pg.auth(self.ctx) / "PG_VERSION").read_text(), "16")
        self.assertEqual((pg.portal(self.ctx) / "PG_VERSION").read_text(), "17")
        self.assertEqual(upgrade.old_start.read_text(), "auto")
        self.assertTrue(link.is_symlink())

    def test_idempotent_credentials(self):
        (self.lab / "auth").mkdir()
        source = self.lab / "cube-sso"
        source.mkdir()
        (source / ".env").write_text("PG_USER='authentik'\n")
        (source / "auth.yml").write_text(
            "services: {postgresql: {}, server: {}, worker: {}}\nvolumes: {database: {}}"
        )
        with patch.object(m.os, "chown"):
            m.configure_compose(self.ctx, "auth")
            env = self.lab / "auth/.env"
            first = env.read_bytes()
            m.configure_compose(self.ctx, "auth")
            self.assertEqual(env.read_bytes(), first)
            self.assertEqual(env.stat().st_mode & 0o777, 0o600)
        auth = yaml.safe_load((self.lab / "auth/compose.yaml").read_text())
        self.assertEqual(auth["services"]["postgresql"]["environment"]["PGDATA"],
                         "/var/lib/postgresql/18/docker")
        self.assertIn("-h 127.0.0.1", auth["services"]["postgresql"]["healthcheck"]["test"][-1])
        for key, service in auth["services"].items():
            self.assertEqual(service["logging"], {"driver": "json-file", "options": {"max-size": "50m", "max-file": "5"}})
            self.assertEqual(service["container_name"], f"cube-sso-{self.ctx.state['core_ids']['sso']}-{key}")
        self.assertEqual(
            auth["services"]["postgresql"]["volumes"],
            ["./database:/var/lib/postgresql"],
        )
        self.assertEqual(
            auth["networks"]["default"]["labels"][m.LABEL], self.ctx.instance
        )

    def test_ldap_logging(self):
        (self.lab / "ldap").mkdir()
        source = self.lab / "cube-sso"
        source.mkdir()
        (source / "ldap.yml").write_text("services: {ldap: {}}")
        m.configure_compose(self.ctx, "ldap")
        cfg = yaml.safe_load((self.lab / "ldap/compose.yaml").read_text())
        self.assertEqual(cfg["services"]["ldap"]["logging"], {
            "driver": "json-file", "options": {"max-size": "50m", "max-file": "5"}
        })

    def test_mount_substitution(self):
        ctx = self.ctx
        cfg = {
            "Config": {
                "Labels": {
                    m.LABEL: ctx.instance,
                    "com.docker.compose.project.working_dir": str(self.lab / "auth"),
                    "com.docker.compose.service": "postgresql",
                }
            },
            "Mounts": [
                {
                    "Type": "bind",
                    "Destination": "/var/lib/postgresql/data",
                    "Source": str(self.lab / "auth/database"),
                }
            ],
        }

        def docker(*args):
            if args[1] == "inspect":
                return json.dumps([cfg])
            return (
                m.sso_name(ctx, "postgresql")
                if "label=com.docker.compose.project=auth" in args
                else ""
            )

        with patch.object(m, "run", side_effect=docker):
            m.verify_projects(ctx)
            cfg["Mounts"][0]["Source"] = str(self.lab / "foreign")
            with self.assertRaisesRegex(RuntimeError, "挂载"):
                m.verify_projects(ctx)

    def test_foreign_project_using_sso_name(self):
        name = m.sso_name(self.ctx, "server")
        def docker(*args):
            return name if args[1] == "ps" and "--filter" not in args else ""
        with patch.object(m, "run", side_effect=docker):
            with self.assertRaisesRegex(RuntimeError, "其他项目"):
                m.verify_projects(self.ctx)

    def test_directory_replacement(self):
        ctx = self.ctx
        path = self.data / "portal-pg"
        path.mkdir()
        ctx.state["management_dirs"] = {str(path): m.stamp(path)}
        path.rename(self.data / "old")
        path.mkdir()
        with self.assertRaisesRegex(RuntimeError, "目录已替换"):
            m.verify(ctx)

    def test_template(self):
        env = dict(m.site_env(self.ctx.config), LDAP="172.18.0.0/16")
        text = m.template("internal", env)
        self.assertEqual(text.count("location = /cube-toolkit/"), 1)
        route = text.split("location = /cube-toolkit/")[1].split("}")[0]
        self.assertIn("allow " + env["LAN"] + "; deny all;", route)
        self.assertIn("X-Cube-Client-IP $remote_addr", route)
        self.assertIn("server_name " + env["PORTAL"] + ";", text.split("server {")[-1])

    def test_failed_step_can_resume(self):
        job = Mock(side_effect=[RuntimeError("interrupted"), None])
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            m.step(self.ctx, "directory", job)
        m.step(self.ctx, "directory", job)
        m.step(self.ctx, "directory", job)
        self.assertEqual(job.call_count, 2)
        self.ctx.save.assert_called_once()

    def test_reject_live_database_even_if_record_says_stopped(self):
        self.ctx.state.update(status="stopped", pg_version="17")
        with (
            patch.object(m, "run", return_value="active"),
            self.assertRaisesRegex(RuntimeError, "Portal PostgreSQL"),
        ):
            m.assert_databases_stopped(self.ctx)
        with (
            patch.object(m, "run", side_effect=["inactive", "true"]),
            self.assertRaisesRegex(RuntimeError, "SSO PostgreSQL"),
        ):
            m.assert_databases_stopped(self.ctx)
        pg = self.lab / "auth/database"
        pg.mkdir(parents=True)
        (pg / "postmaster.pid").touch()
        with (
            patch.object(m, "run", return_value="inactive"),
            self.assertRaisesRegex(RuntimeError, "PID"),
        ):
            m.assert_databases_stopped(self.ctx)

    def test_portal_requires_backend(self):
        with (
            patch.object(m, "run", side_effect=["200", "502", "401"]) as probe,
            patch.object(m.time, "sleep"),
        ):
            m.wait_portal(self.ctx)
        self.assertEqual(probe.call_count, 3)
        self.assertTrue(probe.call_args.args[-1].endswith("/cube-sessions/api/state"))

    def lifecycle_setup(self):
        self.ctx.state.update(
            status="running",
            management_ready=True,
            pg_version="17",
            core_ids={"management": self.ctx.instance, "sso": str(uuid4())},
        )
        (self.lab / ".instance").write_text(self.ctx.instance)
        (self.lab / "guard").mkdir()
        (self.data / "portal-pg").mkdir()
        self.enterContext(patch.object(m, "PG_MOUNT", self.data / "portal-pg"))
        (m.PG_MOUNT / "db").mkdir()
        (m.PG_MOUNT / "db/PG_VERSION").write_text("17\n")
        for key in ("NGINX", "SYSTEMD", "PG_CONF"):
            path = self.data / key
            path.mkdir()
            self.enterContext(patch.object(m, key, path))
        (m.PG_CONF / "17/cube").mkdir(parents=True)
        for path, content in m.pg_files(self.ctx, "17").items():
            path.parent.mkdir(exist_ok=True)
            path.write_text(content)
        for name in m.SITES:
            (m.NGINX / name).write_text("old-" + name)
        self.ctx.state["sites"] = {name: m.digest(m.NGINX / name) for name in m.SITES}
        unit = m.SYSTEMD / "cube-policy.service"
        unit.write_text("unit")
        self.ctx.state["managed_units"] = {unit.name: m.digest(unit)}
        self.ctx.state["ssh_files"] = {}
        self.active = True
        self.events = []
        real_run = m.run

        def command(*args, **kwargs):
            self.events.append(args)
            if args[0] == "install":
                self.assertEqual(args[-1].parent in (m.NGINX, m.SYSTEMD), True)
                return real_run(*args, **kwargs)
            if args[0] == "pg_conftool":
                return f"data_directory = '{m.PG_MOUNT}/db'"
            if args[:2] == ("systemctl", "show"):
                return "active" if self.active else "inactive"
            if args[:2] == ("systemctl", "is-active"):
                return "active"
            if args[0] == "systemctl" and args[-1] == m.pg_unit(self.ctx):
                self.active = args[1] == "start"
            if args[0] == "runuser":
                self.assertTrue(self.active)
                return str(m.PG_MOUNT / "db")
            if args[:2] == ("docker", "inspect"):
                return "false"
            if args[:3] == ("docker", "network", "inspect"):
                return "172.22.0.0/16"
            if args[0] == "curl":
                return "401"
            if args[0] == "python3" and str(args[1]).endswith("identity.py"):
                return json.dumps(self.ctx.state["core_ids"])
            return ""

        self.enterContext(patch.object(m, "run", side_effect=command))
        self.enterContext(patch.object(m, "verify_projects"))
        self.enterContext(patch.object(m, "restore_ssh"))
        self.enterContext(patch.object(m, "ssh_files", return_value=[]))
        self.install = self.enterContext(patch.object(m, "install_ssh"))

    def test_dormant_radius_reconciles_without_start(self):
        self.lifecycle_setup()
        self.ctx.config["bmc"]["enabled"] = True
        self.ctx.state["radius_active"] = False
        with patch.object(m, "health"):
            m.start(self.ctx)
        prefix = ("docker", "compose", "-p", "cube-bmc-radius")
        self.assertEqual([args[4:] for args in self.events if args[:4] == prefix], [("create",)])

    def test_remove_and_retry_restore(self):
        self.lifecycle_setup()
        m.lifecycle(self.ctx, "remove")
        self.ctx.state["status"] = "removed"
        self.assertFalse(self.active)
        self.assertFalse((m.NGINX / "cube.conf").exists())
        self.assertEqual((m.PG_CONF / "17/cube/start.conf").read_text(), "manual\n")
        with (
            patch.object(m, "health", side_effect=RuntimeError("timeout")),
            self.assertRaisesRegex(RuntimeError, "timeout"),
        ):
            m.up(self.ctx)
        self.assertTrue(self.ctx.state["restoring"])
        self.assertIn("allow 172.22.0.0/16;", (m.NGINX / "internal.conf").read_text())
        m.up(self.ctx)
        self.install.assert_called_once()
        self.assertNotIn("restoring", self.ctx.state)
        self.assertTrue(self.active)
        self.assertEqual((m.PG_CONF / "17/cube/start.conf").read_text(), "auto\n")
        self.assertEqual(self.link.readlink(), self.lab)
        for name in m.SITES:
            self.assertEqual((m.NGINX / name).stat().st_mode & 0o777, 0o644)
            self.assertEqual(m.digest(m.NGINX / name), self.ctx.state["sites"][name])

    def test_restore_does_not_overwrite_foreign_site(self):
        self.lifecycle_setup()
        m.lifecycle(self.ctx, "remove")
        self.ctx.state["status"] = "removed"
        (m.NGINX / "cube.conf").write_text("foreign")
        with self.assertRaisesRegex(RuntimeError, "冲突"):
            m.up(self.ctx)
        self.assertFalse(self.active)
        self.assertEqual((m.NGINX / "cube.conf").read_text(), "foreign")

    def test_backup_then_start(self):
        self.lifecycle_setup()
        self.ctx.module = m
        self.ctx.lifecycle = lambda op: m.lifecycle(self.ctx, op)
        with patch.object(main.archive, "create", side_effect=m.assert_databases_stopped) as create:
            main.Context.backup(self.ctx)
        create.assert_called_once_with(self.ctx)
        self.assertTrue(self.active)
        self.install.assert_not_called()
        self.assertTrue(
            any(
                call[0] == "runuser" and call[-1] == "show data_directory"
                for call in self.events
            )
        )

    def test_error_redaction(self):
        with self.assertRaises(RuntimeError) as raised:
            m.run("bash", "-c", "echo secret_output >&2; exit 17")
        self.assertNotIn("secret_output", str(raised.exception))
        self.assertIn("17", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
