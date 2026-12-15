"""Read-only projections of one exact Mail folder. No FTS writes or network."""
from __future__ import annotations

import binascii
import quopri
import hashlib
import json
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import max_body_bytes
from .domain.mail import mailbox as display_address
from . import _mail_native as native
from .sources.apple_mail import AppleMailSource, _html_to_text
from .sources.apple_mail_paths import account_label, mailbox_data_dir, mailbox_name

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

    def scan(self, rows):
        """Only the local Mail index supplies paths. No file paths in tool inputs."""
        try:
            self.data = mailbox_data_dir(self.source._mail_dir, self.url).resolve(strict=True)
        except FileNotFoundError:
            return [("missing", None)] * len(rows)
        if not self.data.is_relative_to(self.source._mail_dir.resolve()):
            raise ValueError("Mailbox directory outside Mail store")
        return native.scan(self.data, self.scope, [
            (int(row["id"]), str(row["_gid"])) for row in rows
        ])

    def fingerprints(self, rows):
        files = self.scan(rows)
        if any(status == "unavailable" for status, _ in files):
            raise OSError("Incomplete file scan, previous checkpoint retained")
        hashes = native.fingerprints([
            (json.dumps(row, separators=(",", ":")), key)
            for row, (_, key) in zip(rows, files, strict=True)
        ])
        return {row["id"]: sig for row, sig in zip(rows, hashes, strict=True)}

    def enrich(self, rows, cache, body=False):
        """Batch both sides of the native boundary. Keep body batches small."""
        records = [row for row in rows if not row.get("missing_id")]
        files = self.scan(records)
        hits = cache.lookup([key for _, key in files if key])
        requests, targets = [], []
        for item, (status, key) in zip(records, files, strict=True):
            if key is None:
                self.unavailable(item, status)
            elif key in hits and not body:
                item.update(hits[key])
                self.stats["hits"] += 1
            else:
                requests.append((int(item["id"]), str(item["_gid"]), key))
                targets.append(item)
        if not requests:
            return
        parsed = native.parse_batch(self.data, self.scope, requests, body)
        for item, (_, _, key), result in zip(targets, requests, parsed, strict=True):
            status, reply, types, parts = result
            if status not in ("full", "partial"):
                self.unavailable(item, status)
                continue
            meta = dict(is_reply=reply, attachment_types=types,
                        attachment_count=len(types), coverage=status)
            if key not in hits or hits[key] != meta:
                cache.put(key, meta)
            self.stats["parsed"] += 1
            item.update(meta)
            if body:
                try:
                    item["body_text"], item["body_html"] = render(parts)
                except (ValueError, binascii.Error, UnicodeError):
                    self.unavailable(item, "unavailable")
                    continue
                self.stats["bodies"] += 1

    def unavailable(self, item, status):
        self.stats[status] += 1
        item.update(dict.fromkeys(META + BODY))
        item["coverage"] = status


def render(parts):
    """Retain the existing Python codecs and HTML-to-text contract."""
    texts, htmls = [], []
    for html, charset, encoding, payload in parts:
        if encoding == "base64":
            payload = binascii.a2b_base64(payload)
        elif encoding == "quoted-printable":
            payload = quopri.decodestring(payload)
        elif encoding not in ("", "7bit", "8bit", "binary"):
            raise ValueError("Unsupported transfer encoding")
        try:
            text = payload.decode(charset, errors="replace")
        except (LookupError, AttributeError):
            text = payload.decode("utf-8", errors="replace")
        if text:
            (htmls if html else texts).append(text)
    html = "\n\n".join(htmls)
    text = "\n\n".join(texts) or (_html_to_text(html) if html else "")
    limit = max_body_bytes()
    if limit and len(text) > limit:
        text = text[:limit] + "\n[…body truncated…]"
    if limit and len(html) > limit:
        html = html[:limit] + "\n<!-- body truncated -->"
    return text, html
