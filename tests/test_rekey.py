import base64
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import rekey


def key(n):
    return "ssh-ed25519 " + base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0 " + bytes([n])*32).decode()


class TestRekey(unittest.TestCase):
    def test_hosts(self):
        self.assertEqual(rekey.parse(["192.0.2.1 "+key(1), "192.0.2.2 "+key(2)]),
                         {"192.0.2.1":key(1), "192.0.2.2":key(2)})

    def test_duplicates_and_bad_input(self):
        for lines in [[],["host "+key(1)], ["192.0.2.1 bad key"], ["192.0.2.1 "+key(1)+" #"],
                      ["192.0.2.1 "+key(1), "192.0.2.2 "+key(1)],
                      ["192.0.2.1 "+key(1), "192.0.2.1 "+key(2)]]:
            with self.assertRaises(ValueError):
                rekey.parse(lines)
