"""Read-only projections of one exact Mail folder. No FTS writes or network."""
from __future__ import annotations

import email
import email.errors
import hashlib
import json
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import max_body_bytes
from .domain.mail import mailbox as display_address
from .mime_parts import walk_parts
from .sources.apple_mail import (
    AppleMailSource, _parse_emlx, _partial_attachments, _read_emlx_bytes,
)
from .sources.apple_mail_paths import (
    account_label, find_emlx_path, mailbox_data_dir, mailbox_name,
)

INDEX = ("id", "subject", "from_addr", "date", "unread", "flagged",
         "flag_color", "has_attachment", "thread_id", "size")
EXTRA = ("to", "cc", "snippet")
META = ("is_reply", "attachment_count", "attachment_types", "coverage")
BODY = ("body_text", "body_html")
ALL = INDEX + EXTRA + META + BODY


def digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


@contextmanager
def snapshot(conn):
    conn.execute("BEGIN")
    try:
        yield
    finally:
        conn.rollback()


def recipients(conn, ids):
    result = defaultdict(lambda: ([], []))
    for start in range(0, len(ids), 750):
        block = ids[start:start + 750]
        sql = f"""SELECT r.message, r.type, a.comment, a.address
                  FROM recipients r JOIN addresses a ON a.ROWID=r.address
                  WHERE r.message IN ({','.join('?' * len(block))})
                  ORDER BY r.message, r.position"""
        for mid, kind, name, address in conn.execute(sql, block):
            if kind != 2:  # Never expose Bcc.
                result[mid][int(kind == 1)].append(display_address(name, address))
    return result


class Folder:
    def __init__(self, source: AppleMailSource, account: str, mailbox: str):
        if not account or not mailbox:
            raise ValueError("An exact account and mailbox are required")
        self.source = source
        self.account = account
        self.mailbox = mailbox
        self.scope = digest([str(source._mail_dir.resolve()), account, mailbox])
        self.data = None
        self.stats = Counter()

    def read(self, fields, ids=None, sender=None, subject=None, after=None,
             before=None, offset=0, limit=None):
        """Finish the DB snapshot before starting any filesystem work."""
        db = self.source._conn
        with snapshot(db):
            hits = [(i, url, total) for i, url, total in db.execute(
                "SELECT ROWID,url,total_count FROM mailboxes WHERE url IS NOT NULL"
            ) if "://" in url and account_label(url) == self.account
                    and mailbox_name(url) == self.mailbox]
            if len(hits) != 1:
                raise ValueError("Unknown or ambiguous mailbox, check list_mailboxes")
            folder_id, self.url, self.advertised = hits[0]
            have = self.source._have
            date = "date_sent" if have("messages", "date_sent") else "date_received"
            where = ["m.mailbox=?"]
            args = [folder_id]
            if have("messages", "deleted"):
                where.append("m.deleted=0")
            if ids is not None:
                where.append(f"m.ROWID IN ({','.join('?' * len(ids))})")
                args.extend(ids)
            if sender:
                where.append("a.address=? COLLATE NOCASE")
                args.append(sender)
            if subject:
                where.append("instr(lower(s.subject),lower(?)) > 0")
                args.append(subject)
            for op, stamp in ((">=", after), ("<", before)):
                if stamp:
                    dt = datetime.fromisoformat(stamp)
                    if dt.tzinfo is None:
                        raise ValueError("Use an ISO timestamp with timezone")
                    where.append(f"m.{date} {op} ?")
                    args.append(dt.timestamp())
            cols = ["m.ROWID AS id", "s.subject", "a.address", "a.comment",
                    f"m.{date} AS stamp", "m.read",
                    "EXISTS(SELECT 1 FROM attachments t WHERE t.message=m.ROWID) AS attached"]
            for col in ("conversation_id", "size", "flagged", "flag_color", "global_message_id"):
                cols.append(f"m.{col}" if have("messages", col) else f"NULL AS {col}")
            if "snippet" in fields:
                cols.append("(SELECT summary FROM summaries WHERE ROWID=m.summary) AS snippet"
                            if have("messages", "summary") and have("summaries", "summary")
                            else "'' AS snippet")
            sql = ("SELECT " + ",".join(cols) + self.source._BASE_FROM + " WHERE "
                   + " AND ".join(where) + " ORDER BY stamp DESC,m.ROWID DESC")
            if limit is not None:
                sql += " LIMIT ? OFFSET ?"
                args.extend([limit, offset])
            rows = db.execute(sql, args).fetchall()
            people = recipients(db, [r["id"] for r in rows]) if {"to", "cc"} & set(fields) else None
        result = []
        for r in rows:
            item = dict(id=str(r["id"]), subject=r["subject"] or "",
                        from_addr=display_address(r["comment"], r["address"]),
                        date=datetime.fromtimestamp(r["stamp"] or 0, timezone.utc).isoformat(),
                        unread=not bool(r["read"]), has_attachment=bool(r["attached"]),
                        flagged=None if r["flagged"] is None else bool(r["flagged"]),
                        flag_color=r["flag_color"], thread_id=str(r["conversation_id"] or ""),
                        size=r["size"], _sender=r["address"] or "", _gid=r["global_message_id"])
            if people is not None:
                item["to"], item["cc"] = people[r["id"]]
            if "snippet" in fields:
                item["snippet"] = r["snippet"] or ""
            result.append(item)
        return result

    def locate(self, item):
        if self.data is None:
            try:
                self.data = mailbox_data_dir(self.source._mail_dir, self.url)
            except FileNotFoundError:
                self.data = False
        path = find_emlx_path(self.data, int(item["id"])) if self.data else None
        if not path:
            return None, None, None
        stat = path.stat()
        partial = path.name.endswith(".partial.emlx")
        fetched = _partial_attachments(path, int(item["id"])) if partial else None
        key = digest([self.scope, item["id"], item["_gid"], partial, stat.st_ino,
                      stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size,
                      sorted((k, v[1]) for k, v in (fetched or {}).items())])
        return path, fetched, key

    def enrich(self, item, cache, body=False):
        try:
            path, fetched, key = self.locate(item)
            if not path:
                return self.unavailable(item, "missing")
            meta = cache.get(key)
            parsed = _parse_emlx(path, max_body_bytes()) if body else None
            if meta is None:
                if parsed is not None:
                    # A body request already walked the MIME structure. Reuse it.
                    hdr = {k.lower(): v for k, v in parsed["headers"].items()}
                    reply = bool(hdr.get("in-reply-to") or hdr.get("references"))
                    types = [a.mime for a in parsed["attachments"]
                             if fetched is None or a.attachment_id in fetched]
                else:
                    # Parse MIME structure without decoding payloads, rendering
                    # HTML or constructing every structured header.
                    msg = email.message_from_bytes(_read_emlx_bytes(path))
                    reply = bool(msg.get("In-Reply-To") or msg.get("References"))
                    types = []
                    n = 0
                    for part_id, part, attached in walk_parts(msg):
                        if attached:
                            n += 1
                            if fetched is None or (part_id or str(n)) in fetched:
                                types.append(part.get_content_type())
                meta = dict(is_reply=reply, attachment_types=types, attachment_count=len(types),
                            coverage="partial" if fetched is not None else "full")
                if self.locate(item)[2] != key:
                    return self.unavailable(item, "changed")
                cache.put(key, meta)
                self.stats["parsed"] += 1
            else:
                self.stats["hits"] += 1
                if parsed is not None and self.locate(item)[2] != key:
                    return self.unavailable(item, "changed")
            if parsed is not None:
                for name in BODY:
                    item[name] = parsed[name]
                self.stats["bodies"] += 1
            item.update(meta)
        except (OSError, ValueError, LookupError, TypeError, email.errors.MessageError, RecursionError):
            self.unavailable(item, "unavailable")

    def unavailable(self, item, status):
        self.stats[status] += 1
        item.update(dict.fromkeys(META + BODY))
        item["coverage"] = status
