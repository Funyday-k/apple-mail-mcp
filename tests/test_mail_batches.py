"""Offline moves against disposable Mail indexes. Apple events never leave the fixture."""
from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import subprocess
import sys

import pytest
from mcp import Client, StdioServerParameters

from email_mcp import mail_batches as batch, mail_moves, plans, triage
from email_mcp.sources.apple_mail import AppleMailSource
from tests.test_mcp_wire import _envelope, _server_env, WIRE_TIMEOUT

ACCOUNT = "AAAAAAAA-0000-0000-0000-000000000001"


@pytest.fixture
def store(mail_fixture, monkeypatch):
    monkeypatch.setenv("EMAIL_MCP_TRIAGE_VERIFY_INTERVAL", "0")
    db = sqlite3.connect(mail_fixture / "MailData" / "Envelope Index")
    with db:
        db.execute("UPDATE mailboxes SET url=? WHERE ROWID=1", (f"ews://{ACCOUNT}/Inbox",))
        db.execute("INSERT INTO mailboxes(ROWID,url) VALUES(3,?)",
                   (f"ews://{ACCOUNT}/%E5%AD%98%E6%A1%A3",))
        db.execute("INSERT INTO subjects VALUES (5, 'Job Finished, OK')")
        db.executemany("INSERT INTO message_global_data VALUES(?,?)",
                       [(10000+i, f"<{i}@test.invalid>") for i in range(825)])
        db.executemany("""INSERT INTO messages
            (ROWID,subject,sender,mailbox,read,global_message_id,date_sent)
            VALUES(?,5,3,1,1,?,1714600000)""", [(1000+i, 10000+i) for i in range(825)])
    yield AppleMailSource(mail_fixture), db
    db.close()


def plan(source, **extra):
    return batch.create(source, ACCOUNT, "Inbox", **extra)


@pytest.fixture
def moves(store, monkeypatch):
    _, db = store
    calls = []

    def run(script, timeout):
        assert "whose" not in script
        assert "considering case" in script
        ids = list(map(int, re.findall(r"«class mssg» id (\d+)", script)))
        target = 3 if 'set dstBox to mailbox "存档"' in script else 1
        assert 1 <= len(ids) <= 25 and script.count("move itemRef") == len(ids)
        calls.append(ids)
        with db:
            db.executemany("UPDATE messages SET mailbox=?,ROWID=ROWID+5000 WHERE ROWID=?",
                           [(target, i) for i in ids])
        return subprocess.CompletedProcess([], 0, "OK\n", "")

    monkeypatch.setattr(triage, "_run_osascript", run)
    return calls


@pytest.mark.parametrize("n", [1, 10, 25, 50, 100, 200, 769, 816])
def test_bulk_sizes_and_replacement_rowids(store, moves, n):
    source, db = store
    ids = [str(1000+i) for i in range(n)]
    preview = plan(source, ids=ids)
    assert preview["batches"] == (n+199)//200
    assert preview["remaining"] == n and preview["destination"] == "存档"
    assert len(preview["messages"]) == min(20, n)
    pid = preview["plan_id"]
    if n > 20:
        assert batch.status(source, pid, offset=20, limit=1)["messages"][0]["state"] == "ready"
    assert not moves
    outcome = batch.apply(source, pid)
    assert outcome["verified"] == n and outcome["status"] == "applied"
    assert len(moves) == outcome["scripts"] == (n+24)//25
    assert batch.apply(source, pid)["verified"] == n and len(moves) == (n+24)//25
    reverse = batch.restore(source, pid)
    assert reverse["plan_id"] != pid and reverse["remaining"] == n
    assert batch.apply(source, reverse["plan_id"])["verified"] == n
    assert batch.status(source, pid)["status"] == "drift"
    assert db.execute("SELECT count(*) FROM messages WHERE mailbox=3").fetchone()[0] == 0


def test_exact_filters_and_legacy_claim_isolation(store, moves):
    source, db = store
    with db:
        db.execute("UPDATE messages SET flagged=1 WHERE ROWID=1025")
        db.execute("UPDATE messages SET read=0 WHERE ROWID=1026")
    p = plan(source, sender_exact="OPS-BOT@cern.ch", subject_prefix="job ",
             subject_contains=["FINISHED", "ok"], subject_excludes=["failed"],
             older_than_days=5, has_attachment=False)
    assert p["count"] == 823
    with pytest.raises(triage.TriageError):
        triage.apply_plan(source, p["plan_id"])
    assert not moves
    with pytest.raises(triage.TriageError):
        batch.status(source, "../state")
    with pytest.raises(triage.TriageError):
        batch.status(source, p["plan_id"], limit=201)
    assert plan(source, ids=["1025"], flagged=True)["count"] == 1


@pytest.mark.parametrize("filters", [
    {}, {"subject_prefix": ""}, {"ids": ["-1"]}, {"ids": []}, {"ids": ["1000"]*2},
    {"ids": ["1000","300"]}, {"ids": ["1000","999999"]}, {"ids": ["100"]},
    {"ids": ["200"]}, {"sender_exact": "ops-bot"}, {"subject_prefix":"Job", "before":"2027-01-01"},
    {"ids":["1000"],"action":"delete"}, {"ids":["1000"],"action":"move_to","destination":"Trash"},
    {"ids":["1000"],"subject_excludes":["OK"]}, {"ids":["1000"],"action":"archive","destination":"Inbox"}
])
def test_reject_unsafe_queries(store, moves, filters):
    with pytest.raises(triage.TriageError):
        plan(store[0], **filters)
    assert not moves


def test_ambiguous_archive_and_cap(store, monkeypatch):
    source, db = store
    monkeypatch.setattr(batch, "MAX_TOTAL", 10)
    with pytest.raises(triage.TriageError, match="Narrow"):
        plan(source, subject_prefix="Job")
    with db:
        db.execute("INSERT INTO mailboxes(ROWID,url) VALUES(4,?)", (f"ews://{ACCOUNT}/Archive",))
    with pytest.raises(triage.TriageError, match="ambiguous"):
        plan(source, ids=["1000"])


def test_protect_flag_changes_and_expiry(store, moves):
    source, db = store
    pid = plan(source, ids=["1000"])["plan_id"]
    with db:
        db.execute("UPDATE messages SET flagged=1 WHERE ROWID=1000")
    with pytest.raises(triage.TriageError, match="changed"):
        batch.apply(source, pid)
    p = plans.load(pid)
    p.expires_at = "2020-01-01T00:00:00+00:00"
    plans.save(p)
    assert batch.status(source,pid)["status"] == "expired"
    with pytest.raises(triage.TriageError, match="expired"):
        batch.apply(source, pid)
    assert not moves


def test_sync_duplicates_block_undo(store, moves):
    source, db = store
    pid = plan(source, ids=["1000"])["plan_id"]
    assert batch.apply(source,pid)["verified"] == 1
    with db:
        db.execute("""INSERT INTO messages(ROWID,subject,sender,mailbox,read,global_message_id,date_sent)
                      VALUES(4000,5,3,3,1,10000,1714600000)""")
    report = batch.status(source,pid)
    assert report["duplicates"] == 1 and report["verified"] == 0 and report["status"] == "drift"
    with pytest.raises(triage.TriageError):
        batch.restore(source,pid)
    assert len(moves)==1


def test_crash_after_move_and_recovery(store, moves, monkeypatch):
    source, _ = store
    pid = plan(source, ids=[str(i) for i in range(1000,1040)])["plan_id"]
    run = triage._run_osascript

    def lost_reply(*args, **kwargs):
        run(*args, **kwargs)
        raise KeyboardInterrupt

    with plans.own_batch(pid):
        with pytest.raises(triage.TriageError, match="running"):
            batch.apply(source,pid)
    monkeypatch.setattr(triage,"_run_osascript",lost_reply)
    with pytest.raises(KeyboardInterrupt):
        batch.apply(source,pid)
    assert batch.status(source,pid)["verified"]==25
    with pytest.raises(triage.TriageError, match="resume"):
        batch.apply(source,pid)
    monkeypatch.setattr(triage,"_run_osascript",run)
    assert batch.apply(source,pid,resume=True)["verified"]==40
    assert len(moves)==2 and set(moves[0]).isdisjoint(moves[1])


def test_timeout_no_blind_replay(store, monkeypatch):
    source, _ = store
    pid = plan(source, ids=["1000"])["plan_id"]
    calls = []

    def timeout(script, timeout):
        calls.append(script)
        raise subprocess.TimeoutExpired("osascript", timeout)

    monkeypatch.setattr(triage, "_run_osascript", timeout)
    assert batch.apply(source,pid)["last_error"] == "timeout"
    assert batch.apply(source,pid,resume=True)["pending"] == 1
    assert len(calls)==1


def test_localized_dialog_guards(monkeypatch):
    seen = []

    def run(script,timeout):
        seen.append(script)
        return subprocess.CompletedProcess([],0,"WRONG_DIALOG","")

    monkeypatch.setattr(triage,"_run_osascript",run)
    assert triage._gui_delete_mailbox('mailbox "X" of account id "A"', "A", "X") == (False,"WRONG_DIALOG")
    script=seen[0]
    assert all(key in script for key in ["删除邮箱…","刪除信箱…","Delete Mailbox…",
               "count of mailboxes","count of messages","id of account","repeat 40 times"])
    assert script.rindex("my safeSelection()") < script.index("click button confirmTitle")
    assert not triage._gui_delete_mailbox("unused","A","parent/child")[0] and len(seen)==1


def test_stdio_batch_preview_apply_status_and_restore(store, mail_fixture, tmp_path):
    # Only the fixture actor writes SQL. It runs in a child with isolated HOME.
    script = """
from email_mcp import triage, server
import os, re, sqlite3, subprocess
def actor(script,timeout):
    ids = re.findall(r'«class mssg» id (\\d+)', script)
    assert ids==['1000']
    db = sqlite3.connect(os.path.join(os.environ["EMAIL_MCP_MAIL_DIR"], "MailData/Envelope Index"))
    with db:
        db.execute("UPDATE messages SET mailbox=3 WHERE ROWID=1000")
    return subprocess.CompletedProcess([],0,"OK","")
triage._run_osascript=actor
raise SystemExit(server.main([]))
"""
    env = _server_env(tmp_path, mail_fixture, EMAIL_MCP_READ_ONLY="0")
    async def exercise():
        params = StdioServerParameters(command=sys.executable, args=["-c",script],env=env)
        async with Client(params) as c:
            async def call(verb, **params):
                return _envelope(await c.call_tool("mailbox_batch_"+verb,params))
            args = dict(account=ACCOUNT,mailbox="Inbox")
            bad = await call("plan",**args,ids=["300"])
            assert not bad["ok"] and bad["code"]=="selection_changed"
            p = await call("plan",**args,ids=["1000"])
            assert p["ok"] and p["count"]==1
            pid=p["plan_id"]
            result = await call("apply", plan_id=pid)
            assert result["verified"] == 1
            assert "attachment_pending" not in result["messages"][0]
            assert (await call("status",plan_id=pid))["pending"]==0
            assert (await call("restore",plan_id=pid))["destination"]=="Inbox"
    asyncio.run(asyncio.wait_for(exercise(), WIRE_TIMEOUT))


def test_recovery_keeps_unverified_chunk_out_of_retry(store, monkeypatch):
    source, db = store
    ids = [str(i) for i in range(1000, 1040)]
    pid = plan(source, ids=ids)["plan_id"]
    calls = []

    def partial(plan, messages, *, grouped):
        calls.append(len(messages))
        with db:
            db.execute("UPDATE messages SET mailbox=3 WHERE ROWID=?", (messages[0].rowid,))
        return "timeout", 220

    monkeypatch.setattr(mail_moves, "move_chunk", partial)
    result = batch.apply(source, pid)
    assert (result["verified"], result["pending"], result["remaining"]) == (1, 24, 15)
    assert batch.apply(source, pid, resume=True)["pending"] == 24
    assert calls == [25]


def test_guarded_exchange_never_uses_predicate_move(store):
    source, _ = store
    p = plans.load(plan(source, ids=["1000", "1001"])["plan_id"])
    with pytest.raises(ValueError):
        mail_moves.render_move(p, p.messages, grouped=True)
    script = mail_moves.render_move(p, p.messages, grouped=False)
    assert script.rindex('return "MISMATCH"') < script.index('move itemRef')
    assert 'whose' not in script


def test_local_grouped_moves(store):
    src, db = store
    with db:
        db.execute("UPDATE mailboxes SET url=replace(url,'ews://','local://')")
    p = plans.load(plan(src, ids=["1000", "1001"])["plan_id"])
    script = mail_moves.render_move(p, p.messages, grouped=True)
    assert script.count("move (every") == 1 and "id is 1000" in script and "id is 1001" in script


def test_flagged_color_preserved_and_silent_drift_rejected(store, moves):
    source, db = store
    with db:
        db.execute("UPDATE messages SET flagged=1,flag_color=2 WHERE ROWID=1000")
    pid = plan(source, ids=["1000"], flagged=True)["plan_id"]
    assert batch.apply(source, pid)["verified"] == 1
    with db:
        db.execute("UPDATE messages SET flag_color=5 WHERE ROWID=6000")
    assert batch.status(source, pid)["status"] == "drift"
    with pytest.raises(triage.TriageError):
        batch.restore(source, pid)


@pytest.mark.parametrize("before,after", [("ops-bot@cern.ch", ""), ("", "ops-bot@cern.ch")])
def test_ews_redundant_sender_after_move_and_restore(store, moves, before, after):
    source, db = store
    with db:
        db.execute("UPDATE addresses SET comment=? WHERE ROWID=3", (before,))
    pid = plan(source, ids=["1000"])["plan_id"]
    assert batch.apply(source, pid)["verified"] == 1
    with db:
        db.execute("UPDATE addresses SET comment=? WHERE ROWID=3", (after,))
    assert batch.status(source, pid)["verified"] == 1
    assert batch.restore(source, pid)["remaining"] == 1
    assert moves == [[1000]]


@pytest.mark.parametrize("address,comment", [
    ("other@cern.ch", "ops-bot@cern.ch"), ("ops-bot@cern.ch", "Another Name"),
    ("", "ops-bot@cern.ch"), ("ops-bot@cern.ch", "other@cern.ch"),
])
def test_sender_drift_still_blocks_restore(store, moves, address, comment):
    source, db = store
    with db:
        db.execute("UPDATE addresses SET comment=address WHERE ROWID=3")
    pid = plan(source, ids=["1000"])["plan_id"]
    batch.apply(source, pid)
    with db:
        db.execute("UPDATE addresses SET address=?,comment=? WHERE ROWID=3", (address, comment))
    assert batch.status(source, pid)["status"] == "drift"
    with pytest.raises(triage.TriageError):
        batch.restore(source, pid)


def test_sender_still_strict_before_move(store, moves):
    source, db = store
    with db:
        db.execute("UPDATE addresses SET comment=address WHERE ROWID=3")
    pid = plan(source, ids=["1000"])["plan_id"]
    with db:
        db.execute("UPDATE addresses SET comment='' WHERE ROWID=3")
    with pytest.raises(triage.TriageError):
        batch.apply(source, pid)
    assert moves == []


@pytest.fixture
def attachment_clock(store, monkeypatch):
    source, db = store
    with db:
        db.execute("INSERT INTO attachments(message,name) VALUES(1000,'report.pdf')")
    clock = [0.0]
    monkeypatch.setattr(batch, "monotonic", lambda: clock[0])
    monkeypatch.setenv("EMAIL_MCP_TRIAGE_VERIFY_INTERVAL", "2")
    monkeypatch.setattr(batch, "sleep", lambda seconds: clock.__setitem__(0, clock[0]+seconds))
    return clock


@pytest.mark.parametrize("late", [False, True])
def test_ews_attachment_index_can_lag_or_disappear_after_chunk(
        store, moves, attachment_clock, monkeypatch, late):
    source, db = store
    pid = plan(source, ids=["1000"])["plan_id"]
    original = source.move_locations
    probes = []

    def observe(*args):
        rows = original(*args)
        if rows[0]["mailbox_rowid"] == 3:
            now = attachment_clock[0]
            probes.append(now)
            # A brief positive observation during reindexing is insufficient.
            rows[0]["has_attachment"] = int((late and now == 0) or 6 <= now < 8 or now >= 12)
        return rows

    monkeypatch.setattr(source, "move_locations", observe)
    result = batch.apply(source, pid)
    assert result["verified"] == 1 and result["status"] == "applied"
    assert len([t for t in probes if t >= 12]) >= 3
    assert moves == [[1000]]


def test_ews_missing_attachment_stays_pending_and_is_never_replayed(
        store, moves, attachment_clock):
    source, db = store
    pid = plan(source, ids=["1000"])["plan_id"]
    result = batch.apply(source, pid)
    assert result["pending"] == 1 and result["messages"][0]["attachment_pending"]
    assert result["verified"] == 0 and 4 < attachment_clock[0] <= 55
    assert batch.apply(source, pid, resume=True)["pending"] == 1
    with pytest.raises(triage.TriageError):
        batch.restore(source, pid)
    with db:
        db.execute("UPDATE attachments SET message=6000 WHERE message=1000")
    assert "attachment_pending" not in batch.status(source, pid)["messages"][0]
    assert batch.apply(source, pid, resume=True)["status"] == "applied"
    assert moves == [[1000]]


def test_ews_sender_display_and_address_case_can_change_together(store, moves):
    source, db = store
    with db:
        db.execute("UPDATE addresses SET comment=address,address='OPS-BOT@cern.ch' WHERE ROWID=3")
    pid = plan(source, ids=["1000"])["plan_id"]
    batch.apply(source, pid)
    with db:
        db.execute("UPDATE addresses SET comment='',address='ops-bot@cern.ch' WHERE ROWID=3")
    assert batch.status(source, pid)["verified"] == 1
    assert batch.restore(source, pid)["remaining"] == 1


def test_attachment_not_accepted_on_a_single_last_sample(store, moves, attachment_clock, monkeypatch):
    source, db = store
    pid = plan(source, ids=["1000"])["plan_id"]
    original = source.move_locations

    def observe(*args):
        rows = original(*args)
        if rows[0]["mailbox_rowid"] == 3:
            rows[0]["has_attachment"] = int(attachment_clock[0] >= 45)
        return rows

    monkeypatch.setattr(source, "move_locations", observe)
    result = batch.apply(source, pid)
    assert result["verified"] == 0 and result["messages"][0]["attachment_pending"]
    assert moves == [[1000]]


def test_attachment_wait_requires_other_guards(store, moves, attachment_clock, monkeypatch):
    source, db = store
    pid = plan(source, ids=["1000"])["plan_id"]
    original = source.move_locations

    def observe(*args):
        rows = original(*args)
        if rows[0]["mailbox_rowid"] == 3:
            rows[0]["read"] = 0
        return rows

    monkeypatch.setattr(source, "move_locations", observe)
    result = batch.apply(source, pid)
    assert result["pending"] == 1 and "attachment_pending" not in result["messages"][0]
    assert attachment_clock[0] <= 4 and moves == [[1000]]
