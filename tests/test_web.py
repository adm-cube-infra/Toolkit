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

    def test_foreign_receiver_fails(self):
        self.d["receiver"]["instance"] = str(uuid4())
        with self.assertRaises(ValueError):
            web.validate(self.ctx, self.info, self.d)

    def test_persistent_application_credentials(self):
        for kind in ("ai", "overleaf"):
            self.update(kind)
            web.render_app(self.ctx, self.info, self.d)
            project = web.project(self.ctx)
            key = (project / "instance_key").read_text()
            raw = (project / "compose.yaml").read_text()
            web.render_app(self.ctx, self.info, self.d)
            self.assertEqual(raw, (project / "compose.yaml").read_text())
            self.assertEqual(key, (project / "instance_key").read_text())
            cfg = yaml.safe_load(raw)
            self.assertEqual(cfg["name"], "cube-" + self.ctx.instance)
            for key, service in cfg["services"].items():
                self.assertEqual(service["container_name"], web.container(self.ctx, key))
                self.assertEqual(service["labels"]["org.cube.instance"], self.ctx.instance)
                self.assertTrue(all(p.startswith("127.0.0.1:") for p in service.get("ports", [])))
            if kind == "overleaf":
                data = cfg["services"]
                self.assertNotIn("ports", data["mongo"])
                self.assertNotIn("ports", data["redis"])
                self.assertEqual(
                    data["bindings"]["environment"]["OVERLEAF_REDIS_PASS"],
                    data["sharelatex"]["environment"]["OVERLEAF_REDIS_PASS"],
                )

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
        site = web.template("site.conf", EXTRA="", **webvars)
        self.assertIn("https://127.0.0.1:3200/snapshot", site)
        self.assertIn("allow 192.0.2.1;", site)
        self.assertIn("http://127.0.0.1:3100", site)
        self.assertNotIn("@", site)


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
