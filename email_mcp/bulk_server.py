"""Opt-in read-only MCP companion. Run with python -m email_mcp.bulk_server."""
from __future__ import annotations

import json
import os
from collections import Counter
from contextlib import nullcontext
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from . import __version__
from .bulk_cache import open_cache
from .bulk_index import ALL, BODY, EXTRA, INDEX, META, Folder
from .sources.apple_mail import AppleMailSource

server = MCPServer("apple-mail-bulk", version=__version__, log_level="WARNING")
READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
MAX_BYTES = 6_000_000


@lru_cache(maxsize=1)
def source():
    return AppleMailSource()


def cache():
    path = os.environ.get("APPLE_MAIL_BULK_CACHE")
    if not path or not Path(path).is_absolute():
        raise ValueError("Set APPLE_MAIL_BULK_CACHE to an absolute private directory")
    return open_cache(Path(path))


def select_fields(fields):
    fields = list(dict.fromkeys(["id"] + (fields if fields is not None else list(INDEX))))
    if not set(fields).issubset(ALL):
        raise ValueError(f"Choose fields from {ALL}")
    if set(fields).intersection(META + BODY) and "coverage" not in fields:
        fields.append("coverage")
    return fields


def project(folder, rows, fields, offset, more, preview=0):
    body = bool(set(fields).intersection(BODY))
    detailed = body or bool(set(fields).intersection(META))
    output = []
    size = 0
    with cache() if detailed else nullcontext() as store:
        batch = 8 if body else 512
        for index, row in enumerate(rows):
            if detailed and index % batch == 0:
                folder.enrich(rows[index:index + batch], store, body)
            if row.get("missing_id"):
                output.append(row)
                continue
            data = {k: row[k] for k in fields}
            if preview and data["body_text"] is not None:
                data["preview_truncated"] = len(data["body_text"]) > preview
                data["body_text"] = data["body_text"][:preview]
            length = len(json.dumps(data, ensure_ascii=False).encode())
            if length > MAX_BYTES:
                if not output:
                    raise ValueError("Single record exceeds byte limit, narrow fields or use preview")
                more = True
                break
            if size + length > MAX_BYTES:
                more = True
                break
            size += length
            output.append(data)
    return dict(results=output, count=len(output), stats=dict(folder.stats),
                next_offset=offset + len(output) if more else None)


@server.tool(annotations=READ)
def search_emails_bulk(account: str, mailbox: str, fields: list[str] | None = None,
                       sender: str | None = None, subject: str | None = None,
                       after: str | None = None, before: str | None = None,
                       limit: int = 5000, offset: int = 0) -> dict[str, Any]:
    """One exact folder. Filter by exact sender, subject fragment, ISO bounds [after,before).
    Default index fields: id, subject, from_addr, date, unread, flagged, flag_color,
    has_attachment, thread_id, size. Optional to, cc, snippet, is_reply, attachment_count,
    attachment_types, coverage. Follow next_offset until null. For bodies use get_emails_bulk.
    """
    keys = select_fields(fields)
    if set(keys).intersection(BODY) or offset < 0 or not 1 <= limit <= 10000:
        raise ValueError("Use index/metadata fields, nonnegative offset, limit 1..10000")
    folder = Folder(source(), account, mailbox)
    rows = folder.read(keys, sender=sender, subject=subject, after=after, before=before,
                       offset=offset, limit=limit+1)
    return project(folder, rows[:limit], keys, offset, len(rows) > limit)


@server.tool(annotations=READ)
def get_emails_bulk(account: str, mailbox: str, ids: list[str],
                    view: Literal["index", "metadata", "preview", "full"] = "metadata",
                    preview_chars: int = 500, offset: int = 0) -> dict[str, Any]:
    """Explicit folder-scoped IDs. Deduplicate in request order. Index 10000, metadata
    1000, preview 500 or full 100 per page. Repeat original IDs with next_offset.
    Missing/out-of-scope IDs return a missing_id record. No binary attachments.
    """
    if not 1 <= len(ids) <= 10000 or not 1 <= preview_chars <= 10000 or offset < 0:
        raise ValueError("Expected 1..10000 IDs, 1..10000 preview chars and nonnegative offset")
    if any(not i.isascii() or not i.isdecimal() or len(i) > 18 for i in ids):
        raise ValueError("Expected decimal envelope IDs")
    unique = list(dict.fromkeys(str(int(i)) for i in ids))
    cap = {"index": 10000, "metadata": 1000, "preview": 500, "full": 100}[view]
    page = unique[offset:offset + cap]
    keys = list(INDEX + EXTRA)
    if view != "index":
        keys.extend(META)
    if view == "preview":
        keys.append("body_text")
    elif view == "full":
        keys.extend(BODY)
    folder = Folder(source(), account, mailbox)
    rows = {r["id"]: r for r in folder.read(keys, ids=page)}
    ordered = [rows.get(i, {"id": i, "missing_id": True}) for i in page]
    return project(folder, ordered, keys, offset, offset + len(page) < len(unique),
                   preview_chars if view == "preview" else 0)


@server.tool(annotations=READ)
def mailbox_overview(account: str, mailbox: str, top_n: int = 20,
                     attachment_details: bool = False) -> dict[str, Any]:
    """Count local messages, flags, UTC months and top addresses/domains. Optionally
    inspect MIME types (counts per message), reply headers and file coverage.
    """
    if not 1 <= top_n <= 200:
        raise ValueError("top_n must be 1..200")
    folder = Folder(source(), account, mailbox)
    rows = folder.read(INDEX)
    senders = Counter(r["_sender"].lower() for r in rows)
    domains = Counter(r["_sender"].lower().rpartition("@")[2] for r in rows)
    result = dict(total=len(rows), advertised=folder.advertised,
                  unread=sum(r["unread"] for r in rows),
                  flagged=sum(r["flagged"] is True for r in rows),
                  unknown_flag=sum(r["flagged"] is None for r in rows),
                  indexed_attachments=sum(r["has_attachment"] for r in rows),
                  months=dict(Counter(r["date"][:7] for r in rows)),
                  senders=dict(senders.most_common(top_n)), domains=dict(domains.most_common(top_n)))
    if attachment_details:
        coverage, types = Counter(), Counter()
        replies = attached = images = 0
        with cache() as store:
            for start in range(0, len(rows), 512):
                folder.enrich(rows[start:start + 512], store)
            for row in rows:
                coverage[row["coverage"]] += 1
                replies += bool(row["is_reply"])
                kinds = set(row["attachment_types"] or [])
                types.update(kinds)
                attached += bool(kinds or row["has_attachment"])
                images += bool(kinds) and all(t.startswith("image/") for t in kinds)
        result.update(coverage=dict(coverage), attachment_types=dict(types.most_common(top_n)),
                      with_attachments=attached, image_only=images, replies=replies,
                      stats=dict(folder.stats))
    return result


@server.tool(annotations=READ)
def mailbox_changes(account: str, mailbox: str, since: str | None = None) -> dict[str, Any]:
    """Reconcile local folder IDs, flags, recipients and file availability. Supply the
    last successfully processed checkpoint. Initial call lists all IDs as added.
    Moves are removals/additions. Expired checkpoints require explicit rescan.
    """
    folder = Folder(source(), account, mailbox)
    rows = folder.read(INDEX + EXTRA)
    state = folder.fingerprints(rows)
    with cache() as store:
        delta = store.changes(folder.scope, state, since)
        if len(json.dumps(delta)) > MAX_BYTES:
            raise ValueError("Too many changes for one result, checkpoint not advanced")
    return dict(total=len(rows), advertised=folder.advertised, **delta)


if __name__ == "__main__":
    server.run()
