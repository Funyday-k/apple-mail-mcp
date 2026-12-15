#!/usr/bin/env python3
"""Benchmark batch planning and verification using only synthetic messages.

Run from a dev checkout. The mock Apple event handler never invokes Mail.
Wall time here is Python, SQLite and file I/O, not Exchange latency.
"""
from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from email_mcp import mail_batches, triage
from email_mcp.sources.apple_mail import AppleMailSource
from tests.conftest import _build_envelope_index

ACCOUNT = "AAAAAAAA-0000-0000-0000-000000000001"


def run(size: int):
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
        "HOME": tmp, "EMAIL_MCP_STATE_DIR": str(Path(tmp) / "state"),
        "EMAIL_MCP_TRIAGE_MAX": "200", "EMAIL_MCP_TRIAGE_VERIFY_INTERVAL": "0",
    }):
        store = Path(tmp) / "V10"
        index = store / "MailData" / "Envelope Index"
        _build_envelope_index(index)
        source = AppleMailSource(store)
        db = sqlite3.connect(index)
        with db:
            db.execute("UPDATE mailboxes SET url=? WHERE ROWID=1", (f"ews://{ACCOUNT}/Inbox",))
            db.execute("INSERT INTO mailboxes(ROWID,url) VALUES(3,?)", (f"ews://{ACCOUNT}/Archive",))
            db.executemany("INSERT INTO message_global_data VALUES(?,?)",
                           [(50000+i, f"<sim-{i}@example.invalid>") for i in range(size)])
            db.executemany("""INSERT INTO messages
                (ROWID,subject,sender,mailbox,read,global_message_id,date_sent)
                VALUES(?,1,1,1,1,?,1714600000)""", [(1000+i, 50000+i) for i in range(size)])
        calls = Counter()

        def actor(script, timeout):
            rows = [int(i) for i in re.findall(r"«class mssg» id (\d+)", script)]
            if "whose" in script or len(rows) != script.count("move itemRef"):
                raise RuntimeError("Unexpected EWS script")
            calls.update(rows)
            with db:
                db.executemany("UPDATE messages SET mailbox=3,ROWID=ROWID+10000 WHERE ROWID=?",
                               [(rid,) for rid in rows])
            return subprocess.CompletedProcess([], 0, "OK", "")

        with patch.object(triage, "_run_osascript", actor):
            start = perf_counter()
            preview = mail_batches.create(source, ACCOUNT, "Inbox",
                                          ids=[str(1000+i) for i in range(size)])
            planned = perf_counter()
            receipt = mail_batches.apply(source, preview["plan_id"])
            applied = perf_counter()
            checked = mail_batches.status(source, preview["plan_id"])
        db.close()
        if (calls != Counter(range(1000, 1000+size)) or
                checked["verified"] != size or receipt["status"] != "applied"):
            raise RuntimeError("Unexpected selection or unverified move")
        return dict(mode="synthetic", messages=size, scripts=receipt["scripts"],
                    batches=receipt["batches"], verified=checked["verified"],
                    plan_ms=round(1000*(planned-start), 1), apply_ms=round(1000*(applied-planned), 1))


if __name__ == "__main__":
    for size in (1, 10, 25, 50, 100, 200, 769, 816):
        print(json.dumps(run(size)))
