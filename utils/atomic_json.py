"""Crash-safe JSON persistence for cog data files."""

import json
import os
import tempfile
from pathlib import Path


def write_json_atomic(path, data, **dump_kwargs):
    """Write `data` as JSON to `path` so readers never see a partial file.

    Serializes first, writes to a temp file in the same directory, fsyncs it,
    then swaps it into place with os.replace. If anything fails before the
    swap, the previous file is left untouched.
    """
    path = Path(path)
    payload = json.dumps(data, **dump_kwargs)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = path.stat().st_mode & 0o777
    except FileNotFoundError:
        mode = 0o644

    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise
