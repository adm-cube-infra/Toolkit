"""Restricted collector input. Keep only this node's most recent snapshot."""

import json
import os
import sys
import tempfile
from pathlib import Path

directory = Path.home() / "live"
while line := sys.stdin.buffer.readline(1048577):
    if len(line) > 1048576 or type(json.loads(line).get("at_us")) is not int:
        break
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as f:
        f.write(line)
        os.fchmod(f.fileno(), 0o640)
    Path(f.name).replace(directory / "snapshot.json")
