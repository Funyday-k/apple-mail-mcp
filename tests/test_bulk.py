"""No live accounts. Reuse the V10 fixture and mutate only its private copy."""
import sqlite3

import pytest

from email_mcp import bulk_index, bulk_server as api
from email_mcp.bulk_cache import open_cache
from email_mcp.bulk_index import AppleMailSource

LOCAL = "AAAAAAAA-0000-0000-0000-000000000001"
OTHER = "BBBBBBBB-0000-0000-0000-000000000002"
SCOPE = (LOCAL, "Inbox")


@pytest.fixture
def local(mail_fixture, monkeypatch, tmp_path):
    src = AppleMailSource(mail_fixture)
    monkeypatch.setattr(api, "source", lambda: src)
    monkeypatch.setenv("APPLE_MAIL_BULK_CACHE", str(tmp_path / "private"))
    return src


def test_projection_without_files_or_recipient_loop(local, monkeypatch):
    def fail(*_):
        pytest.fail("Index lookup must not fetch a file or individual recipient list")

    monkeypatch.setattr(local, "_recipients_for", fail)
    monkeypatch.setattr(bulk_index.Folder, "locate", fail)
    queries = []
    local._conn.set_trace_callback(queries.append)
    rows = api.search_emails_bulk(*SCOPE, fields=["to", "cc", "flagged"])["results"]
    assert len([q for q in queries if "FROM recipients" in q]) == 1
    assert [r["id"] for r in rows] == ["101", "100", "200"]
    assert len(rows[0]["cc"]) == 1 and not rows[1]["cc"]
    assert set(rows[0]) == {"id", "to", "cc", "flagged"}


def test_metadata_no_body_decode_and_coverage(local, monkeypatch):
    def fail(*_):
        pytest.fail("Metadata should not render bodies")

    monkeypatch.setattr(bulk_index, "_parse_emlx", fail)
    found = api.mailbox_overview(*SCOPE, attachment_details=True)
    assert found["total"] == 3 and found["unread"] == 1
    assert found["coverage"] == {"full": 2, "missing": 1}
    assert found["attachment_types"] == {"text/csv": 1}
    assert found["stats"] == {"parsed": 2, "missing": 1}
    rows = api.get_emails_bulk(*SCOPE, ["200", "101", "101", "300"])
    assert rows["stats"]["hits"] == 1
    assert rows["results"][0]["is_reply"] is None
    assert rows["results"][1]["attachment_count"] == 1
    assert rows["results"][2] == {"id": "300", "missing_id": True}


def test_filters_scoped_ids_and_paging(local, monkeypatch):
    with pytest.raises(ValueError):
        api.search_emails_bulk(LOCAL, "In%")
    with pytest.raises(ValueError):
        api.get_emails_bulk(*SCOPE, ["1) OR 1=1"])
    with pytest.raises(ValueError):
        api.search_emails_bulk(*SCOPE, fields=["_gid"])
    with pytest.raises(ValueError):
        api.search_emails_bulk(*SCOPE, after="2024-05-01")
    assert api.search_emails_bulk(*SCOPE, sender="ops-bot@cern.ch",
                                  subject="PRODUCTION")["count"] == 1
    assert api.search_emails_bulk(*SCOPE, subject="%")["count"] == 0
    first = api.search_emails_bulk(*SCOPE, limit=1)
    assert first["next_offset"] == 1
    assert api.search_emails_bulk(*SCOPE, offset=1)["count"] == 2
    monkeypatch.setattr(api, "MAX_BYTES", 20)
    assert api.search_emails_bulk(*SCOPE, fields=[])["next_offset"] == 1


def test_preview_full_and_cached_private_data(local, tmp_path):
    preview = api.get_emails_bulk(*SCOPE, ["100"], view="preview", preview_chars=5)
    item = preview["results"][0]
    assert item["preview_truncated"] and len(item["body_text"]) == 5
    assert "body_html" not in item
    actual = api.get_emails_bulk(*SCOPE, ["100"], view="full")["results"][0]
    assert actual["body_text"] == local.get("100").body_text
    api.mailbox_changes(*SCOPE)
    path = tmp_path / "private" / "bulk-v1.sqlite"
    assert path.stat().st_mode & 0o777 == 0o600
    raw = path.read_bytes()
    for token in (b"cern.ch", b"I2C disclosure", b"production.csv", b"should be retracted"):
        assert token not in raw


def test_reconciliation_retry_late_arrival_and_move(local, mail_fixture):
    first = api.mailbox_changes(*SCOPE)
    assert first["initial"] and len(first["added"]) == 3
    token = first["checkpoint"]
    assert api.mailbox_changes(*SCOPE, since=token)["checkpoint"] == token
    with sqlite3.connect(mail_fixture / "MailData/Envelope Index") as db:
        db.execute("UPDATE messages SET flagged=1,read=1 WHERE ROWID=100")
        db.execute("UPDATE messages SET mailbox=2 WHERE ROWID=101")
        db.execute("INSERT INTO messages(ROWID,mailbox,subject,date_sent) VALUES (102,1,2,1)")
    delta = api.mailbox_changes(*SCOPE, since=token)
    assert delta["added"] == ["102"] and delta["modified"] == ["100"]
    assert delta["removed"] == ["101"]
    assert api.mailbox_changes(*SCOPE, since=token) == delta
    with pytest.raises(ValueError):
        api.mailbox_changes(OTHER, "[Gmail]/All Mail", token)
    late = next(mail_fixture.rglob("100.emlx"))
    late.with_name("200.emlx").write_bytes(late.read_bytes())
    assert api.mailbox_changes(*SCOPE, delta["checkpoint"])["modified"] == ["200"]
    api.mailbox_overview(*SCOPE, attachment_details=True)
    late.write_bytes(b"In-Reply-To: <original>\n\nNew body")
    record = api.get_emails_bulk(*SCOPE, ["100"])["results"][0]
    assert record["is_reply"] and record["flagged"]


def test_cache_rollback_and_permissions(tmp_path):
    folder = tmp_path / "safe"
    with pytest.raises(RuntimeError):
        with open_cache(folder) as cache:
            token = cache.changes("scope", {"1": "hash"}, None)["checkpoint"]
            raise RuntimeError("simulated interruption")
    with open_cache(folder) as cache:
        with pytest.raises(ValueError):
            cache.changes("scope", {}, token)
    folder.chmod(0o755)
    with pytest.raises(ValueError):
        with open_cache(folder):
            pass


def test_body_cold_uses_single_parser(local, monkeypatch):
    monkeypatch.setattr(bulk_index, "_read_emlx_bytes",
                        lambda *_: pytest.fail("unexpected second MIME pass"))
    rows = api.get_emails_bulk(*SCOPE, ["101"], view="full")
    assert rows["results"][0]["attachment_types"] == ["text/csv"]
    assert api.get_emails_bulk(*SCOPE, ["101"])["stats"] == {"hits": 1}


def test_partial_attachment_arrival_and_removal(local, mail_fixture):
    path = next(mail_fixture.rglob("101.emlx"))
    path.rename(path.with_name("101.partial.emlx"))
    first = api.get_emails_bulk(*SCOPE, ["101"])["results"][0]
    assert first["coverage"] == "partial" and first["attachment_count"] == 0
    token = api.mailbox_changes(*SCOPE)["checkpoint"]
    part = path.parent.parent / "Attachments" / "101" / "2" / "data.csv"
    part.parent.mkdir(parents=True)
    part.write_bytes(b"1,2")
    assert api.mailbox_changes(*SCOPE, token)["modified"] == ["101"]
    assert api.get_emails_bulk(*SCOPE, ["101"])["results"][0]["attachment_count"] == 1
    part.unlink()
    assert api.get_emails_bulk(*SCOPE, ["101"])["results"][0]["attachment_count"] == 0


def test_same_content_checkpoint_is_repeatable_and_old_ones_expire(tmp_path):
    with open_cache(tmp_path / "safe") as cache:
        first = cache.changes("folder", {}, None)["checkpoint"]
        for i in range(9):
            cache.changes("folder", {str(i): "signature"}, None)
        with pytest.raises(ValueError, match="expired"):
            cache.changes("folder", {}, first)


def test_changes_do_not_parse_messages_or_mutate_mail(local, monkeypatch):
    monkeypatch.setattr(bulk_index, "_read_emlx_bytes", lambda *_: pytest.fail("parsed MIME"))
    monkeypatch.setattr(bulk_index, "_parse_emlx", lambda *_: pytest.fail("parsed MIME"))
    token = api.mailbox_changes(*SCOPE)["checkpoint"]
    assert api.mailbox_changes(*SCOPE, token)["modified"] == []
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        local._conn.execute("UPDATE messages SET flagged=1 WHERE 0")


def test_wire_only_exposes_bulk_reads(mail_fixture, tmp_path):
    import asyncio
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from tests._mcp_sdk import sdk_attr

    async def check():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "email_mcp.bulk_server"],
            env={"HOME": str(tmp_path), "EMAIL_MCP_MAIL_DIR": str(mail_fixture),
                 "APPLE_MAIL_BULK_CACHE": str(tmp_path / "isolated"), "EMAIL_MCP_READ_ONLY": "0"},
        )
        async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert {t.name for t in tools} == {
                "mailbox_changes", "mailbox_overview", "search_emails_bulk", "get_emails_bulk",
            }
            for tool in tools:
                assert sdk_attr(tool.annotations, "read_only_hint", "readOnlyHint")
            reply = await session.call_tool("mailbox_overview", {
                "account": LOCAL, "mailbox": "Inbox", "attachment_details": True,
            })
            assert sdk_attr(reply, "structured_content", "structuredContent")["total"] == 3

    asyncio.run(asyncio.wait_for(check(), timeout=60))
