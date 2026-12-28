"""Check this host's OpenSSH identity without archiving private host keys."""

import base64
import hashlib
from pathlib import Path
import re
import subprocess

PRIVATE = Path("/etc/ssh/ssh_host_ed25519_key")
PUBLIC = PRIVATE.with_suffix(".pub")


def fingerprint(key):
    if not re.fullmatch(r"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43}", key):
        raise ValueError("SSH 主机公钥无效")
    raw = base64.b64decode(key.split()[1], validate=True)
    return "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")


def verified():
    for path, mask in ((PRIVATE, 0o077), (PUBLIC, 0o022)):
        if path.resolve() != path or not path.is_file():
            raise ValueError("请先准备本机 SSH Ed25519 主机密钥对")
        stat = path.stat()
        if stat.st_uid or stat.st_nlink != 1 or stat.st_mode & mask:
            raise ValueError("请核对 SSH 主机密钥的属主和权限 " + str(path))
    public = " ".join(PUBLIC.read_text().split()[:2])
    fingerprint(public)
    derived = subprocess.check_output(
        ["ssh-keygen", "-y", "-P", "", "-f", PRIVATE],
        text=True, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
    )
    if " ".join(derived.split()[:2]) != public:
        raise ValueError("本机 SSH 主机公私钥不匹配")
    return public


def confirm(old_key):
    current = verified()
    print("原 SSH 主机指纹", fingerprint(old_key), flush=True)
    print("现 SSH 主机指纹", fingerprint(current), flush=True)
    if current != old_key:
        print("主机密钥已更换，请在管理端恢复清单中核对原指纹与新公钥", flush=True)
    return current
