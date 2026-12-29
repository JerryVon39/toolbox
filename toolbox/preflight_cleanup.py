"""Recover preflight copies left by terminated desktop backends."""

import os
import re
import sys
import time
from pathlib import Path

if __name__ == "__main__":
    if not os.environ.get("TOOLBOX_DATA_DIR"):
        raise SystemExit(2)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from toolbox import config, output_guard, ownership, storage

_SESSION = re.compile(r"[0-9a-f]{32}")
_SOURCE = re.compile(r"preflight_[0-9a-f]{32}\.[a-z0-9]{1,10}")


def _clean_session(directory):
    lease = directory / storage._LEASE
    if not ownership.plain(lease) or not ownership.identity(lease):
        return 0
    removed = 0
    with lease.open("r+b") as handle:
        # Lock the original one-byte marker throughout deletion. An active
        # backend owns this byte until _close_work_dirs or OS process teardown.
        storage._lock_work_file(handle)
        handle.seek(0)
        if handle.read(2) != b"\0":
            return 0
        for path in directory.iterdir():
            if not _SOURCE.fullmatch(path.name) or not ownership.plain(path):
                continue
            try:
                snapshot = output_guard.fingerprint(path)
                removed += int(output_guard.delete_confirmed(path, snapshot))
            except OSError:
                continue
    if removed:
        storage._remove_empty_work_dir(directory)
    return removed


def startup():
    """Best effort. Ignore unknown files, live leases and inaccessible directories."""
    parent = config.UPLOAD_DIR / storage._WORKSPACE
    if not ownership.plain(parent):
        return 0
    removed = 0
    try:
        for directory in parent.iterdir():
            if not _SESSION.fullmatch(directory.name) or not ownership.plain(directory):
                continue
            try:
                removed += _clean_session(directory)
            except OSError:
                # This includes a non-blocking lock conflict with an active owner.
                continue
    except OSError:
        pass
    return removed


if __name__ == "__main__":
    # The job object closes asynchronously. Give child processes time to
    # release open media files, without holding the workbench open.
    startup()
    time.sleep(0.3)
    startup()
