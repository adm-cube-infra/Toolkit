"""Resolve only release-pinned images, never floating tags."""
from pathlib import Path
import re


def image(ctx, name):
    refs = {}
    for line in (Path(ctx.root) / "database.lock").read_text().splitlines():
        key, ref = line.split()
        if key in refs or not re.fullmatch(re.escape(key) + r":[\w.-]+@sha256:[a-f0-9]{64}", ref):
            raise ValueError("数据库镜像锁无效")
        refs[key] = ref
    if name not in refs:
        raise ValueError("缺少数据库镜像锁 " + name)
    return refs[name]
