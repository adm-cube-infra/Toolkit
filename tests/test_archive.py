from pathlib import Path
from unittest.mock import patch
import io
import os
import tarfile
import tempfile
import unittest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import main, archive
import test_commands


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        self.case = test_commands.CommandTest()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.ctx = self.case.execute("up")
        self.assertEqual(self.ctx.data, self.case.root / "data")
        (self.ctx.data / "payload").write_bytes(b"persistent")
        (self.ctx.data / "alias").symlink_to("/etc/hostname")
        self.case.adapter.backup_metadata = lambda ctx: {"node": "lab"}
        external = self.case.root / "outside"
        external.write_text("system")
        self.case.adapter.backup_paths = lambda ctx: [external, external]
        self.case.execute("stop")
        self.case.execute("backup")
        self.assertEqual(self.case.events.count("stop"), 1)
        self.assertNotIn("start", self.case.events)
        self.file, = (self.case.root / "backups").glob("*.tar")
        self.new = self.case.root / "fresh"
        self.new.mkdir()
        for f in ("images.lock", "versions.lock", "database.lock", "version"):
            (self.new / f).write_bytes((self.case.root / f).read_bytes())
        def rebuild(ctx, old, tree):
            self.assertEqual(ctx.restore_metadata, {"node":"lab"})
            self.assertEqual(old, self.ctx.root)
            self.assertEqual((tree/external.relative_to("/")).read_text(),"system")
        self.case.adapter.restore = rebuild

    def restore(self, check=False, confirm=None):
        with patch.object(main, "ROOT", self.new), patch.object(__import__("builtins"), "input", return_value=confirm or self.ctx.instance):
            archive.restore(self.new, main.Context, main.stamp, (["--check"] if check else []) + [str(self.file)])

    def test_relocate(self):
        self.restore(True)
        self.assertFalse((self.new / "data").exists())
        with self.assertRaisesRegex(ValueError, "取消"):
            self.restore(confirm="wrong")
        self.restore()
        with patch.object(main,"ROOT",self.new):
            clone = main.Context("status")
            self.assertEqual(clone.state["status"],"stopped")
            self.assertEqual(clone.instance,self.ctx.instance)
            self.assertEqual((clone.data/"payload").read_bytes(),b"persistent")
            self.assertEqual(os.readlink(clone.data/"alias"),"/etc/hostname")
        with self.assertRaisesRegex(ValueError, "新 Toolkit"):
            self.restore()

    def test_truncated(self):
        self.file.write_bytes(self.file.read_bytes()[:-50])
        with self.assertRaisesRegex(ValueError, "校验失败"):
            self.restore()

    def test_other_version(self):
        version = self.new/"version"
        version.write_text("v0.0.2" if version.read_text().strip() == "v0.0.1" else "v0.0.1")
        with self.assertRaisesRegex(ValueError,"锁文件"):
            self.restore()

    def test_interrupted(self):
        self.case.adapter.restore = lambda *args: 1/0
        with self.assertRaises(ZeroDivisionError):
            self.restore()
        with patch.object(main,"ROOT",self.new), self.assertRaisesRegex(ValueError,"上次恢复"):
            main.Context("up")

    def test_traversal(self):
        for name in ("../x", "/tmp/y", "data/link/z"):
            with tarfile.open(self.file, "w") as tar:
                link = tarfile.TarInfo("data/link")
                link.type = tarfile.SYMTYPE
                link.linkname = "/tmp"
                tar.addfile(link)
                tar.addfile(tarfile.TarInfo(name),io.BytesIO())
            with self.assertRaisesRegex(ValueError,"路径|软链接"):
                archive.validate(self.file)
