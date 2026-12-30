"""Offline Web lifecycle guards. No root access, daemon, network or real secrets."""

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
import web


class WebTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.ctx = SimpleNamespace(
            root=ROOT,
            data=self.tmp,
            instance=str(uuid4()),
            action="up",
            save=Mock(),
            kind="ai",
            state={
                "owner": str(uuid4()),
                "web_images": {k: k for k in ("bindings", "ai", "ayakaleaf", "git-bridge")},
            },
            config={"token": "temporary"},
        )
        self.enterContext(patch.object(web.os, "chown"))
        self.info = dict(
            instance=self.ctx.instance,
            kind="ai",
            origin="https://ai.example.net",
            internal_domain="example.net",
            external_domain="example.org",
            management_ip="192.0.2.1",
            host_suffix="",
            receipt="private-proof",
            web_pub="ssh-ed25519 " + "A" * 68,
        )
        self.update("ai")

    def update(self, kind):
        c = self.ctx
        c.kind = kind
        site = kind + "a" * 20
        host = kind + ".example.net"
        self.info.update(kind=kind, origin="https://" + host)
        self.d = dict(
            instance=c.instance,
            client_id=site,
            CUBE_INTERNAL_HOST=host,
            issuer="https://id.example.net/application/o/" + site + "/",
            binding_token="1" * 64,
            client_secret="2" * 64,
            summary_token="5" * 64,
            receiver=dict(
                instance=c.instance,
                site=site,
                bind="127.0.0.1",
                clients={kind: "3" * 64},
                push="4" * 64,
                logout="https://management.example.net/edge-end",
            ),
        )
        c.state["web"] = dict(
            site=site,
            host=host,
            ip="192.0.2.2",
            ports=dict(port=3000, edge=9450, bindings=9451, adapter=9452, db=14338),
        )

    def test_binding_mirror_is_only_a_hostname(self):
        with (
            patch.dict(web.os.environ, CUBE_DEBIAN_MIRROR="deb.example.org"),
            patch.object(web, "run") as run,
            patch.object(web, "output", side_effect=["sha256:" + "a" * 64, "linux/arm64", "linux/arm64"]),
        ):
            web.image(self.ctx, "bindings", self.tmp)
            self.assertIn("DEBIAN_MIRROR=deb.example.org", run.call_args_list[0].args)
            web.os.environ["CUBE_DEBIAN_MIRROR"] = "example.org/path"
            with self.assertRaises(ValueError):
                web.image(self.ctx, "bindings", self.tmp)

    def test_claim_is_idempotent_and_restore_requires_previous_proof(self):
        with (
            patch.object(web, "api", side_effect=lambda *a, **kw: dict(self.info, credentials=self.d)) as api,
            patch.object(web, "host_key", return_value="host"),
        ):
            self.assertEqual(web.claim(self.ctx), web.claim(self.ctx))
            self.assertEqual(api.call_count, 1)
            self.ctx.config["token"] = "replacement"
            web.claim(self.ctx)
            self.assertEqual(api.call_args.kwargs["previous"], self.info["receipt"])
            self.assertNotIn("replacement", (self.tmp / "app/registration.json").read_text())

    def test_ai_mysql_is_private_and_locked(self):
        c = self.ctx
        web.render_app(c, self.info, self.d)
        app = web.project(c)
        cfg = yaml.safe_load((app / "config.yaml").read_text())
        compose = yaml.safe_load((app / "compose.yaml").read_text())
        services = compose["services"]
        db = services["db"]
        for entry in services.values():
            self.assertEqual(entry["environment"]["TZ"], "Asia/Shanghai")
        self.assertIn("--default-time-zone=+08:00", db["command"])
        self.assertIn("time_zone=%27%2B00%3A00%27", (app / "mysql-dsn").read_text())
        self.assertNotIn("ports", db)
        self.assertEqual(db["image"], web.db_images.image(c, "mysql"))
        self.assertIn(f"{c.data}/mysql:/var/lib/mysql", db["volumes"])
        self.assertNotIn("SQLITE_PATH", cfg["environment"])
        self.assertEqual(cfg["secret_files"]["SQL_DSN"], "/run/secrets/mysql-dsn")
        self.assertNotIn("/sqlite", str(services))
        secret = (app / "mysql-user").read_text()
        self.assertNotIn(secret, str(compose))
        self.assertNotIn(secret, str(cfg))
        self.assertNotEqual((app / "mysql-root").read_text(), secret)
        self.assertIn(secret, (app / "mysql-dsn").read_text())
        self.assertIn(secret, (app / "mysql-binding").read_text())
        for service in ("ai", "bindings"):
            self.assertEqual(services[service]["depends_on"]["db"]["condition"], "service_healthy")
        self.assertEqual(services["bindings"]["environment"]["CUBE_AI_SQL_URL_FILE"], "/run/mysql-binding")

    def test_ai_old_sqlite_requires_stopped_and_empty_destination(self):
        c = self.installed()
        db = c.data / "sqlite"
        db.mkdir()
        c.state["web"]["dirs"][str(db)] = web.stamp(db)
        with patch.object(web, "verify"):
            with self.assertRaisesRegex(ValueError, "bin/stop"):
                web.update(c, {})
            c.state["status"] = "stopped"
            with self.assertRaisesRegex(ValueError, "SQLite 数据文件"):
                web.update(c, {})
            (c.data / "mysql").mkdir()
            with self.assertRaisesRegex(ValueError, "目标目录"):
                web.update(c, {})

    def test_ai_sqlite_import_cannot_autostart_after_interruption(self):
        c = self.installed()
        c.state["web"]["import_sqlite"] = True
        with self.assertRaisesRegex(ValueError, "SQLite 迁移中断"):
            web.up(c, existing=(self.info, self.d))

    def test_foreign_receiver_fails(self):
        self.d["receiver"]["instance"] = str(uuid4())
        with self.assertRaises(ValueError):
            web.validate(self.ctx, self.info, self.d)

    def test_persistent_application_credentials(self):
        for kind in ("ai", "overleaf"):
            self.update(kind)
            if kind == "overleaf":
                source = self.tmp / "native"
                (source / "lib/config-seed").mkdir(parents=True)
                (source / "lib/config-seed/version").write_text("6.3.4\n")
                (source / "bin").mkdir()
                for f in ("README.md", "LICENSE", "Deploy.md"):
                    (source / f).touch()
                self.ctx.source = Mock(return_value=source)
                folder = web.leaf.root(self.ctx) / "config"
                folder.mkdir(parents=True)
                (folder / "variables.env").write_text("OVERLEAF_APP_NAME=Test\n")
            web.render_app(self.ctx, self.info, self.d)
            project = web.project(self.ctx)
            key = (project / "instance_key").read_text()
            spec = folder / "docker-compose.override.yml" if kind == "overleaf" else project / "compose.yaml"
            raw = spec.read_text()
            web.render_app(self.ctx, self.info, self.d)
            self.assertEqual(raw, spec.read_text())
            self.assertEqual(key, (project / "instance_key").read_text())
            cfg = yaml.safe_load(raw)
            self.assertEqual(cfg["name"], "cube-" + self.ctx.instance)
            for key, service in cfg["services"].items():
                self.assertEqual(service["logging"], {"driver": "json-file", "options": {"max-size": "50m", "max-file": "5"}})
                self.assertEqual(service["container_name"], web.container(self.ctx, key))
                self.assertEqual(service["labels"]["org.cube.instance"], self.ctx.instance)
                self.assertTrue(all(p.startswith("127.0.0.1:") for p in service.get("ports", [])))
            if kind == "overleaf":
                data = cfg["services"]
                self.assertEqual((folder / "variables.env").read_text(), "OVERLEAF_APP_NAME=Test\n")
                self.assertEqual(data["sharelatex"]["environment"]["EXTERNAL_AUTH"], "oidc")
                self.assertEqual(data["redis"]["command"][-2:], ["--appendonly", "yes"])
                self.assertIn("SIBLING_CONTAINERS_ENABLED=false", (folder / "overleaf.rc").read_text())
                self.assertEqual(data["sharelatex"]["environment"]["OVERLEAF_SITE_LANGUAGE"], "zh-CN")
                (folder / "variables.env").write_text("OVERLEAF_APP_NAME=Test\nOVERLEAF_SITE_LANGUAGE=en\n")
                self.ctx.config["sandboxed_compiles"] = True
                web.render_app(self.ctx, self.info, self.d)
                self.assertNotIn("OVERLEAF_SITE_LANGUAGE", yaml.safe_load(spec.read_text())["services"]["sharelatex"]["environment"])
                self.assertIn("SIBLING_CONTAINERS_ENABLED=true", (folder / "overleaf.rc").read_text())
                self.assertNotIn("ports", data["mongo"])
                self.assertNotIn("ports", data["redis"])
                self.assertEqual(
                    data["bindings"]["environment"]["OVERLEAF_REDIS_PASS"],
                    data["sharelatex"]["environment"]["OVERLEAF_REDIS_PASS"],
                )

    def test_usage_logging_on_upgrade(self):
        self.update("usage")
        web.write_compose(self.ctx, {"db": {"logging": {"driver": "local"}}, "web": {}})
        cfg = yaml.safe_load((web.project(self.ctx) / "compose.yaml").read_text())
        for key in ("db", "web"):
            self.assertEqual(cfg["services"][key]["logging"], {"driver": "json-file", "options": {"max-size": "50m", "max-file": "5"}})

    def test_scoped_names_preserve_compose_identity(self):
        for kind, app, service, role in (
            ("ai", "ai", "ai", "web"),
            ("usage", "usage", "db", "mysql"),
            ("usage", "usage", "web", "web"),
            ("overleaf", "ayakaleaf", "sharelatex", "web"),
            ("overleaf", "ayakaleaf", "git-bridge", "git-bridge"),
        ):
            self.ctx.kind = kind
            self.assertEqual(web.container(self.ctx, service), f"cube-{app}-{self.ctx.instance}-{role}")
            self.assertEqual(web.name(self.ctx), "cube-" + self.ctx.instance)

    def test_wrong_mount_owner_and_path_are_rejected(self):
        c = self.ctx
        info = c.state["web"]
        src = str(self.tmp / "sqlite")
        info["mounts"] = {"ai": {"/data": [src, True]}}
        labels = {
            "org.cube.instance": c.instance,
            "org.cube.owner": c.state["owner"],
            "com.docker.compose.project": web.name(c),
            "com.docker.compose.service": "ai",
        }
        mount = dict(Type="bind", Source=src, Destination="/data", RW=True)
        row = dict(
            Id="container",
            Name="/" + web.name(c) + "-ai-1",
            Config={"Labels": labels},
            State={"Running": False},
            Mounts=[mount],
        )

        def inspect(*args):
            return {"ps": "container", "inspect": json.dumps([row]), "network": ""}[args[1]]

        with patch.object(web, "output", side_effect=inspect):
            web.inspect_docker(c, info)
            info["typed_names"] = True
            with self.assertRaises(ValueError):
                web.inspect_docker(c, info)
            row["Name"] = "/" + web.container(c, "ai")
            web.inspect_docker(c, info)
            mount["Source"] = "/another/instance"
            with self.assertRaises(ValueError):
                web.inspect_docker(c, info)
            mount["Source"] = src
            labels["org.cube.owner"] = "other"
            with self.assertRaises(ValueError):
                web.inspect_docker(c, info)

    def test_replaced_directory_is_rejected_before_docker(self):
        path = self.tmp / "db"
        path.mkdir()
        self.ctx.state["web"]["dirs"] = {str(path): web.stamp(path)}
        path.rename(self.tmp / "previous")
        path.mkdir()
        with self.assertRaises(ValueError):
            web.verify(self.ctx)

    def test_purge_refuses_mount_by_foreign_container(self):
        self.ctx.action = "purge"
        row = dict(Name="/other", Config={"Labels": {}}, Mounts=[dict(Source=str(self.tmp / "mysql"))])
        with (
            patch.object(web, "output", side_effect=["foreign", json.dumps([row])]),
            self.assertRaises(ValueError),
        ):
            web.inspect_docker(self.ctx, self.ctx.state["web"])

    def installed(self):
        c = self.ctx
        c.config = {}
        c.images = {"ai": "target"}
        c.state.update(
            release={"ai": "old", "bindings": "old-local"},
            status="running",
            web_images={"ai": "staged", "bindings": "staged-local"},
        )
        self.info["confirmed"] = True
        app = self.tmp / "app"
        self.manifest = tuple(self.tmp / k for k in ("base", "socket", "script", "edge.service", "site"))
        self.enterContext(patch.object(web, "manifest", return_value=self.manifest))
        web.put(app / "access.json", json.dumps(self.d))
        web.put(app / "registration.json", json.dumps(self.info))
        web.put(app / "compose.yaml", "old compose")
        web.put(self.manifest[-1], "old site")
        c.state["web"].update(
            dirs={str(app): web.stamp(app)},
            system={str(self.manifest[-1]): web.stamp(self.manifest[-1])},
            mounts={"ai": {}},
        )
        return c

    def test_cold_restore_rebases_credentials_before_first_up(self):
        for kind in ("ai", "usage", "overleaf"):
            with self.subTest(kind=kind):
                self.update(kind)
                c = self.ctx
                c.config = {}
                c.images = {kind: "old"}
                self.info["confirmed"] = True
                parent = self.tmp / kind
                old = parent / "old"
                system = parent / "staged"
                c.restore_data = data = system / "data"
                c.restore_metadata = dict(host_key="original")
                c.data = parent / "new/data"
                c.state.update(status="stopped", previous={"ai": "obsolete"})
                app = data / "app"
                web.put(app / "registration.json", json.dumps(self.info))
                web.put(app / "access.json", json.dumps(self.d))
                web.put(app / "secret", "durable")
                web.put(data / "cluster/applications.json", "[]")
                state = c.state["web"]
                state.update(dirs={str(old / "data/app"): [1, 2]}, files={}, users={}, initialized=True,
                             data_keys={str(old / "data/app/secret"): web.digest(app / "secret")})
                paths = tuple(parent / k for k in ("trust", "state", "script", "service", "nginx"))
                web.put(system / paths[0].relative_to("/") / "trust.pem", "trust")
                web.put(system / paths[1].relative_to("/") / "revoked.json", '{"cutoff":123}')
                with (
                    patch.object(web, "manifest", return_value=paths),
                    patch.object(web, "check_config"),
                    patch.object(web.host_identity, "confirm", return_value="fresh") as changed,
                    patch.object(web.host_identity, "verified", return_value="tampered") as pin,
                    patch.object(web.ssl, "create_default_context"),
                    patch.object(web.shutil, "which", return_value=None),
                    patch.object(web, "run") as run,
                ):

                    web.put(app / "secret", "modified")
                    with self.assertRaisesRegex(ValueError, "凭据"):
                        web.restore_check(c, old, system)
                    web.put(app / "secret", "durable")
                    web.restore_check(c, old, system)
                    self.assertFalse(paths[0].exists())
                    c.data.parent.mkdir()
                    data.rename(c.data)
                    web.restore(c, old, system)
                    self.assertTrue(c.state["recovery_pending"])
                    self.assertNotIn("previous", c.state)
                    self.assertEqual(state["dirs"][str(c.data / "app")], web.stamp(c.data / "app"))
                    self.assertEqual(state["data_keys"][str(c.data / "app/secret")],
                                     web.digest(c.data / "app/secret"))
                    self.assertEqual((paths[0] / "trust.pem").read_text(), "trust")
                    self.assertTrue((c.data / "restore-revoked.json").exists())
                    run.assert_not_called()
                    with (
                        patch.object(web, "api", return_value=dict(instance="other")) as api,
                        patch.object(web, "prepare") as prepare,
                        patch.object(web, "up") as up,
                        patch.object(web, "service_images"),
                    ):
                        changed.assert_called_with("original")
                        with self.assertRaisesRegex(ValueError, "密钥再次变化"):
                            web.unchanged(c)
                        pin.return_value = "fresh"
                        with self.assertRaisesRegex(ValueError, "门户"):
                            web.unchanged(c)
                        prepare.assert_not_called()
                        api.return_value = dict(instance=c.instance)
                        web.unchanged(c)
                        up.assert_called_once_with(c, sources=None)
                        self.assertNotIn("recovery_pending", c.state)
                        self.assertFalse((c.data / "restore-revoked.json").exists())

    def test_cold_backup_rejects_running_containers_and_open_rotations(self):
        c = self.installed()
        web.put(self.manifest[0] / "trust.pem", "bundle")
        with patch.object(web, "verify"), patch.object(web, "output", side_effect=["running", "", "inactive"]):
            with self.assertRaisesRegex(ValueError, "仍在运行"):
                web.backup_paths(c)
            self.assertEqual(web.backup_paths(c)[0], self.manifest[0] / "trust.pem")
            web.put(self.manifest[0] / "mysql-rollback.json", "{}")
            with self.assertRaisesRegex(ValueError, "轮换"):
                web.backup_paths(c)

    def test_restore_generated_files_and_images_preserve_database(self):
        c = self.installed()
        web.put(self.tmp / "sqlite/db", "original")
        web.put(self.tmp / "other/site", "unrelated")
        web.put(self.manifest[1] / "revoked.json", "original")
        old = c.state["release"].copy()

        def failed(ctx, **kwargs):
            ctx.state["web_images"] = {"ai": "new"}
            ctx.state["web"]["typed_names"] = True
            web.put(self.tmp / "app/compose.yaml", "new compose")
            web.put(self.manifest[-1], "new site")
            web.put(self.manifest[1] / "revoked.json", "revocation")
            web.put(self.tmp / "sqlite/db", "later write")
            raise RuntimeError("health failure")

        with (
            patch.object(web, "verify"),
            patch.object(web, "service_images", return_value={"ai": "old"}) as images,
            patch.object(web, "prepare"),
            patch.object(web, "up", side_effect=failed),
            patch.object(web, "compose") as compose,
            patch.object(web, "run"),
            patch.object(web, "healthy", return_value=True) as healthy,
            patch.object(web.os, "fchown"),
            self.assertRaisesRegex(RuntimeError, "已恢复并核验"),
        ):
            web.update(c, {})
        self.assertEqual(c.state["release"], old)
        self.assertEqual(c.state["web_images"], old)
        self.assertNotIn("typed_names", c.state["web"])
        self.assertEqual((self.tmp / "app/compose.yaml").read_text(), "old compose")
        self.assertEqual(self.manifest[-1].read_text(), "old site")
        self.assertEqual(c.state["web"]["system"][str(self.manifest[-1])], web.stamp(self.manifest[-1]))
        self.assertEqual((self.tmp / "sqlite/db").read_text(), "later write")
        self.assertEqual((self.manifest[1] / "revoked.json").read_text(), "revocation")
        self.assertEqual((self.tmp / "other/site").read_text(), "unrelated")
        self.assertEqual(web.deployed(c), (self.info, self.d))
        self.assertEqual(images.call_count, 2)
        self.assertIn("--force-recreate", compose.call_args.args)
        healthy.assert_called_once_with(c, self.d)

    def test_failed_recovery_never_claims_success(self):
        c = self.installed()
        with (
            patch.object(web, "verify"),
            patch.object(web, "service_images", return_value={"ai": "old"}),
            patch.object(web, "prepare"),
            patch.object(web, "up", side_effect=RuntimeError()),
            patch.object(web, "restore_deployment", side_effect=RuntimeError()),
            self.assertRaisesRegex(RuntimeError, "恢复未通过"),
        ):
            web.update(c, {})
        self.assertTrue(c.state["web_recovery_required"])
        c.save.assert_called()

    def test_usage_sync_only_when_unchanged(self):
        self.update("usage")
        c = self.installed()
        c.state.update(release={"usage": "old"}, web_images={"usage": "staged"})
        c.state["web"]["initialized"] = True
        web.put(web.project(c) / "applications.json", "[]")
        with (
            patch.object(web, "verify"),
            patch.object(web, "service_images", return_value={"web": "old"}),
            patch.object(web, "prepare") as prepare,
            patch.object(web, "allocate", return_value=c.state["web"]),
            patch.object(web, "install_edge"),
            patch.object(web, "render_usage"),
            patch.object(web, "remember"),
            patch.object(web, "launch_usage"),
            patch.object(web, "healthy", return_value=True),
            patch.object(web, "run"),
            patch.object(web, "proxy"),
            patch.object(web, "inspect_docker"),
            patch.object(web, "streams") as streams,
            patch.object(web, "api", return_value={"ticket": "t", "nodes": []}) as api,
        ):
            web.update(c, {})
            api.assert_not_called()
            streams.assert_not_called()
            with patch.object(web, "lifecycle") as lifecycle:
                web.unchanged(c)
                lifecycle.assert_called_once_with(c, "start")
            streams.assert_not_called()
            c.state["web"]["sources_pending"] = True
            web.unchanged(c)
            self.assertNotIn("sources_pending", c.state["web"])
            self.assertEqual([a.args[1] for a in api.call_args_list], ["sources", "sources", "sources-applied"])
            self.assertEqual(c.state["web_images"], {"usage": "old"})
            streams.assert_called_once_with(c)
            prepare.assert_called_once_with(c)

    def test_database_engine_change_refused_before_launch(self):
        self.update("usage")
        c = self.ctx
        cfg = {"name": web.name(c), "services": {
            "db": {"container_name": web.container(c, "db"), "image": "mysql:new"}
        }}
        with (
            patch.object(web, "output", side_effect=[json.dumps(cfg), "sha256:new"]),
            self.assertRaisesRegex(ValueError, "数据库引擎"),
        ):
            web.remember(c, {"db": "sha256:old"})

    def test_source_comparison_includes_credentials_pause_and_removal(self):
        self.update("usage")
        c = self.ctx
        row = {"id": "c1", "instance": str(uuid4()), "host": "192.0.2.8", "title": "Compute", "usageGid": 10}
        node = dict(row, collector="f" * 64, stream_pub=self.info["web_pub"])
        web.put(web.project(c) / "applications.json", json.dumps([row]))
        web.put(c.data / "c1/secrets/collector", node["collector"])
        web.put(c.data / "c1/stream.pub", node["stream_pub"] + "\n")
        self.assertTrue(web.same_sources(c, [node]))
        self.assertFalse(web.same_sources(c, []))
        for changed in (
            {"collector": "e" * 64},
            {"instance": str(uuid4())},
            {"host": "192.0.2.9"},
            {"stream_pub": "ssh-ed25519 " + "B" * 68},
            {"paused": True},
        ):
            with self.subTest(changed=list(changed)):
                self.assertFalse(web.same_sources(c, [dict(node, **changed)]))

    def test_unchanged_starts_existing_services_without_prepare(self):
        c = self.installed()
        with (
            patch.object(web, "prepare") as prepare,
            patch.object(web, "lifecycle") as lifecycle,
            patch.object(web, "service_images") as images,
        ):
            web.unchanged(c)
        prepare.assert_not_called()
        lifecycle.assert_called_once_with(c, "start")
        images.assert_called_once_with(c)
        self.assertEqual(c.images, c.state["release"])

    def test_prepare_failure_preserves_release_and_never_recreates(self):
        c = self.installed()
        with (
            patch.object(web, "verify"),
            patch.object(web, "service_images", return_value={"ai": "old"}),
            patch.object(web, "prepare", side_effect=RuntimeError("failed to build")),
            patch.object(web, "compose") as compose,
            patch.object(web, "up") as up,
            self.assertRaisesRegex(RuntimeError, "failed to build"),
        ):
            web.update(c, {})
        up.assert_not_called()
        compose.assert_not_called()
        self.assertEqual(c.state["web_images"], c.state["release"])

    def test_container_must_match_local_image(self):
        c = self.installed()
        cfg = {"services": {"ai": {"image": "ref"}}}
        labels = {
            "org.cube.instance": c.instance,
            "org.cube.owner": c.state["owner"],
            "com.docker.compose.project": web.name(c),
            "com.docker.compose.service": "ai",
        }
        row = {"Config": {"Labels": labels}, "State": {"Running": True}, "Image": "original"}
        with (
            patch.object(web, "output", side_effect=[json.dumps(cfg), "container", json.dumps([row]), "new"]),
            self.assertRaisesRegex(ValueError, "镜像不符"),
        ):
            web.service_images(c)

    def test_instance_specific_nginx(self):
        webvars = dict(
            SITE=self.d["client_id"],
            IP="192.0.2.2",
            MGMT="192.0.2.1",
            HOST="ai.example.net",
            CERT="/cert",
            KEY="/key",
            PORT=3000,
            BINDINGS=3100,
            EDGE=3200,
        )
        site = web.site_config(self.ctx, webvars)
        self.assertIn(f"http://unix:/run/cube-edge-{self.d['client_id']}/snapshot.sock:/snapshot", site)
        self.assertIn("allow 192.0.2.1;", site)
        self.assertIn("http://127.0.0.1:3100", site)
        self.assertNotIn("@", site)
        self.assertIn("client_max_body_size 32m;", site)
        self.assertNotIn("http2 on;", site)
        self.assertNotIn("/logo", site)

    def test_leaf_routing_and_http3(self):
        self.update("overleaf")
        values = dict(SITE=self.d["client_id"], IP="192.0.2.10", HOST="leaf.example.org",
                      MGMT="192.0.2.11", CERT="/crt", KEY="/key", PORT=1234, EDGE=2345, BINDINGS=3456)
        site = web.site_config(self.ctx, values)
        self.assertIn("http2 on;", site)
        self.assertNotIn("quic", site)
        self.assertNotIn("Alt-Svc", site)
        self.assertIn("location ~* ^/cube/refresh", site)
        self.assertIn("location = /logo", site)
        self.assertIn(self.ctx.instance + "-logo.png;", site)
        for size in ("100m", "256m", "16m", "64k"):
            self.assertIn("client_max_body_size " + size + ";", site)
        for key in ("proxy_read_timeout", "proxy_send_timeout", "send_timeout"):
            self.assertEqual(site.count(" " + key + " 900s;"), 2)
        self.ctx.config["http3"] = True
        site = web.site_config(self.ctx, values)
        self.assertIn("listen 443 quic;", site)
        # HTTP/3 supplies :authority without a literal Host header.
        self.assertNotIn("proxy_set_header Host $http_host;", site)
        self.assertIn("proxy_set_header Host $host;", site)
        for dual in (False, True):
            with patch.object(web, "ipv6_available", return_value=dual):
                rendered = web.site_config(self.ctx, values)
            self.assertEqual("listen [::]:443 quic;" in rendered, dual)
            self.assertEqual("listen [::]:443 ssl;" in rendered, dual)
            self.assertIn("if ($server_addr != 192.0.2.10)", rendered)
            self.assertNotIn("127.0.0.1:2345", rendered)
            self.assertIn("/snapshot.sock:/snapshot", rendered)
        self.assertIn("http3 on;", site)
        self.assertIn('Alt-Svc \'h3=":443"', site)
        self.assertNotIn("@", site)
        self.ctx.config["http3"] = "false"
        with self.assertRaisesRegex(ValueError, "http3"):
            web.check_config(self.ctx)


class StreamCleanupTests(unittest.TestCase):
    def setUp(self):
        self.username = "cu0123456789abcdefc1"
        self.uid = 59991
        self.owner = dict(instance=str(uuid4()), home=[1, 12])
        self.entry = SimpleNamespace(
            pw_uid=self.uid, pw_dir="/home/" + self.username, pw_gecos=self.owner["instance"]
        )
        self.account = self.enterContext(patch.object(web.pwd, "getpwnam", return_value=self.entry))
        self.enterContext(patch.object(web, "stamp", return_value=self.owner["home"]))
        self.now = 0
        self.enterContext(patch.object(web.time, "monotonic", side_effect=lambda: self.now))
        self.enterContext(patch.object(web.time, "sleep", side_effect=self.advance))

    def advance(self, delay):
        self.now += delay

    def test_login_race_and_busy_account(self):
        with (
            patch.object(web, "signal_stream", side_effect=[True, False, True, False]) as signal_stream,
            patch.object(
                web, "run", side_effect=[web.subprocess.CalledProcessError(8, "userdel"), None]
            ) as run,
        ):
            web.stop_stream(self.username, self.uid, remove=self.owner)
            self.assertEqual(4, signal_stream.call_count)
            self.assertEqual(2, run.call_count)
            self.assertEqual(("userdel", self.username), run.call_args.args)
            self.assertLess(run.call_args.kwargs["timeout"], 60)
            self.assertEqual(4, self.account.call_count)

    def test_busy_limit_and_later_retry(self):
        with (
            patch.object(web, "signal_stream", return_value=False),
            patch.object(web, "run", side_effect=web.subprocess.CalledProcessError(8, "userdel")) as run,
        ):
            with self.assertRaisesRegex(RuntimeError, "仍被占用"):
                web.stop_stream(self.username, self.uid, remove=self.owner)
            self.assertEqual(60, self.now)
            run.side_effect = None
            web.stop_stream(self.username, self.uid, remove=self.owner)
            self.assertEqual(("userdel", self.username), run.call_args.args)

    def test_wrong_account_or_permanent_error_not_retried(self):
        with (
            patch.object(web, "signal_stream", return_value=False),
            patch.object(web, "run", side_effect=web.subprocess.CalledProcessError(1, "userdel")) as run,
        ):
            with self.assertRaises(web.subprocess.CalledProcessError):
                web.stop_stream(self.username, self.uid, remove=self.owner)
            self.entry.pw_uid += 1
            with self.assertRaises(ValueError):
                web.stop_stream(self.username, self.uid, remove=self.owner)
            run.assert_called_once()

    def test_only_matching_ssh_and_live_receive_signal(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            commands = [
                f"sshd-session: {self.username}@notty",
                f"/usr/bin/python3 -I /home/{self.username}/live.py",
                "sshd: other@notty",
                "/usr/bin/sleep 600",
                f"/usr/bin/python3 -I /home/{self.username}/live.py",
            ]
            for index, command in enumerate(commands):
                path = Path(tmp) / str(index + 100)
                (path / "ns").mkdir(parents=True)
                (path / "cmdline").write_bytes(command.replace(" ", "\x00").encode())
                (path / "ns/pid").symlink_to("/proc/self/ns/pid" if index < 4 else path / "cmdline")
                paths.append(path)
            with (
                patch.object(web.Path, "glob", return_value=paths),
                patch.object(web.os, "pidfd_open", side_effect=lambda pid: pid),
                patch.object(web.os, "close"),
                patch.object(web.signal, "pidfd_send_signal") as send,
            ):
                self.assertTrue(web.signal_stream(self.username, web.os.getuid()))
                self.assertEqual([100, 101], [call.args[0] for call in send.call_args_list])
