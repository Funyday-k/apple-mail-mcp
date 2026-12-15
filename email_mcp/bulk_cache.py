"""Private, rebuildable cache. No message text, addresses, subjects or attachment names."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import zlib
from contextlib import contextmanager
from pathlib import Path

from .bulk_index import digest


class Cache:
    def __init__(self, db):
        self.db = db
        self.pending = {}

    def get(self, key):
        row = self.db.execute("SELECT data FROM parts WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else self.pending.get(key)

    def put(self, key, value):
        self.pending[key] = value

    def flush(self):
        if self.pending:
            self.db.executemany("INSERT OR REPLACE INTO parts VALUES (?, ?, ?)",
                                ((k, json.dumps(v), time.time_ns()) for k, v in self.pending.items()))
            self.db.execute("DELETE FROM parts WHERE key IN "
                            "(SELECT key FROM parts ORDER BY stamp DESC LIMIT -1 OFFSET 100000)")

    def changes(self, scope, current, since):
        before = {}
        if since is not None:
            row = self.db.execute("SELECT data FROM snapshots WHERE scope=? AND token=?",
                                  (scope, since)).fetchone()
            if not row:
                raise ValueError("Unknown or expired checkpoint for this mailbox. Rescan explicitly.")
            before = json.loads(zlib.decompress(row[0]))
        token = digest([scope, sorted(current.items())])
        if token != since:
            data = zlib.compress(json.dumps(current, separators=(",", ":")).encode())
            self.db.execute("INSERT OR REPLACE INTO snapshots VALUES (?,?,?,?)",
                            (scope, token, data, time.time_ns()))
            self.db.execute("DELETE FROM snapshots WHERE scope=? AND token IN "
                            "(SELECT token FROM snapshots WHERE scope=? ORDER BY stamp DESC "
                            "LIMIT -1 OFFSET 8)", (scope, scope))
        return dict(checkpoint=token, initial=since is None,
                    added=[k for k in current if k not in before],
                    removed=[k for k in before if k not in current],
                    modified=[k for k in current if k in before and before[k] != current[k]])


@contextmanager
def open_cache(root: Path):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError("Use an owner-only cache directory (0700)")
    path = root / "bulk-v1.sqlite"
    if path.is_symlink():
        raise ValueError("Refusing symlinked cache")
    path.touch(mode=0o600, exist_ok=True)
    if path.stat().st_mode & 0o077 or path.stat().st_uid != os.getuid():
        raise ValueError("Use an owner-only cache file (0600)")
    db = sqlite3.connect(path, timeout=10)
    try:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS parts(key TEXT PRIMARY KEY, data TEXT, stamp INTEGER);
            CREATE TABLE IF NOT EXISTS snapshots(
                scope TEXT, token TEXT, data BLOB, stamp INTEGER, PRIMARY KEY(scope,token));
        """)
        with db:
            cache = Cache(db)
            yield cache
            cache.flush()
    finally:
        db.close()
