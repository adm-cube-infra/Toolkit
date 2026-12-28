"""Use disposable local host keys. Never read the machine's own SSH files."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import host_identity as identity


@unittest.skipUnless(shutil.which("ssh-keygen") and os.getuid() == 0, "root and ssh-keygen required")
class HostIdentityTest(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.keys = [folder / "old", folder / "new"]
        for name in self.keys:
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", name], check=True)
        self.enterContext(patch.object(identity, "PRIVATE", self.keys[1]))
        self.enterContext(patch.object(identity, "PUBLIC", self.keys[1].with_suffix(".pub")))

    def test_changed_fingerprint_matches_openssh(self):
        old = " ".join(self.keys[0].with_suffix(".pub").read_text().split()[:2])
        key = identity.confirm(old)
        self.assertNotEqual(key, old)
        expected = subprocess.check_output(["ssh-keygen", "-lf", identity.PUBLIC], text=True).split()[1]
        self.assertEqual(identity.fingerprint(key), expected)

    def test_wrong_pair_mode_and_symlink(self):
        identity.PRIVATE.chmod(0o640)
        with self.assertRaisesRegex(ValueError, "权限"):
            identity.verified()
        identity.PRIVATE.chmod(0o600)
        identity.PUBLIC.write_bytes(self.keys[0].with_suffix(".pub").read_bytes())
        with self.assertRaisesRegex(ValueError, "不匹配"):
            identity.verified()
        identity.PRIVATE.unlink()
        identity.PRIVATE.symlink_to(self.keys[0])
        with self.assertRaisesRegex(ValueError, "密钥对"):
            identity.verified()
