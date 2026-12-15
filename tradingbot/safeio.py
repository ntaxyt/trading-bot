"""Crash-proof reading and writing of the bot's small JSON state files.

Writing: the new content goes to a temp file first and is swapped in, and the previous good copy
is kept as `<name>.bak`. So a crash, power cut or full disk can never leave a half-written file.
Reading: if the file is damaged, the `.bak` copy is used (and if that is damaged too, the newest
of the daily snapshots in `.snapshots/`, kept for a week); the damaged file is set aside as
`<name>.damaged` so nothing is lost and the bot keeps running.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path

_LOCK = threading.Lock()
_REPAIRS: list[str] = []  # human-readable notes about files that had to be repaired


SNAP_KEEP = 7


def note(text: str) -> None:
    """Record a repair done somewhere else (for example the settings file), to show it to you."""
    _REPAIRS.append(text)


def _snapshot(path: Path) -> None:
    """Once a day, keep a copy of the last good version (a week of them)."""
    d = path.parent / ".snapshots"
    snap = d / f"{path.name}.{time.strftime('%Y%m%d')}"
    if snap.exists():
        return
    d.mkdir(exist_ok=True)
    shutil.copyfile(path, snap)
    for old in sorted(d.glob(f"{path.name}.*"))[:-SNAP_KEEP]:
        old.unlink(missing_ok=True)


def _snapshots(path: Path) -> list[Path]:
    return sorted((path.parent / ".snapshots").glob(f"{path.name}.*"), reverse=True)


def repairs(clear: bool = False) -> list[str]:
    out = list(_REPAIRS)
    if clear:
        _REPAIRS.clear()
    return out


def write_json(path: Path, obj, *, indent: int | None = 1, default=None) -> None:
    path = Path(path)
    text = json.dumps(obj, indent=indent, default=default)
    with _LOCK:
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        if path.exists():
            try:  # keep the last good copy (only if it still parses)
                json.loads(path.read_text(encoding="utf-8"))
                shutil.copyfile(path, path.with_name(path.name + ".bak"))
                _snapshot(path)
            except (OSError, ValueError):
                pass
        os.replace(tmp, path)


def _try(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def read_json(path: Path, default=None):
    """Return the parsed file, else its .bak copy, else `default`. Never raises."""
    path = Path(path)
    if not path.exists():
        bak = path.with_name(path.name + ".bak")
        if not bak.exists() and not _snapshots(path):
            return default
    try:
        return _try(path)
    except (OSError, ValueError):
        pass
    bak = path.with_name(path.name + ".bak")
    note = f"{path.name} was {'damaged' if path.exists() else 'missing'}"
    try:
        if path.exists():
            shutil.copyfile(path, path.with_name(path.name + ".damaged"))
    except OSError:
        pass
    try:
        data = _try(bak)
        note += " and was restored from its backup."
        _REPAIRS.append(note)
        try:
            write_json(path, data)
        except OSError:
            pass
        return data
    except (OSError, ValueError):
        pass
    for snap in _snapshots(path):
        try:
            data = _try(snap)
        except (OSError, ValueError):
            continue
        _REPAIRS.append(note + f" and was restored from the saved copy of {snap.name.rsplit('.', 1)[1]}.")
        try:
            write_json(path, data)
        except OSError:
            pass
        return data
    _REPAIRS.append(note + " and had no backup, so it was reset (the damaged copy was kept).")
    return default
