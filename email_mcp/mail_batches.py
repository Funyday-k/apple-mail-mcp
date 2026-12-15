"""Reviewable, restartable same-account moves over the read-only Mail index."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from math import ceil
from time import monotonic, sleep

from . import audit, config, mail_moves, plans, triage
from .bulk_index import Folder, INDEX
from .plans import Plan, PlanAction, PlanMessage
from .triage_planning import TriageError, scheme, summary

ARCHIVES = {"archive", "archives", "存档", "归档", "封存", "存檔", "歸檔", "アーカイブ",
            "archiv", "archivo", "archivio", "arquivar"}
MAX_TOTAL = 2000
MAX_IDS = 750  # stay below even older SQLite parameter limits


def require(ok, reason, code="invalid_input"):
    if not ok:
        raise TriageError(code, reason)


def _box(source, account, name):
    hit = source.resolve_mailbox(account, name, unique=True)
    require(hit is not None, "Use an existing, indexed mailbox in this account.", "unknown_mailbox")
    triage._as_literal(account)
    triage._as_literal(name)
    return dict(account=account, mailbox=name, mailbox_rowid=hit[0], url=hit[1])


def _archive(source, account):
    matches = [m.name for m in source.mailboxes()
               if m.account == account and m.name.casefold() in ARCHIVES]
    require(len(matches) == 1, "Archive folder missing or ambiguous. Specify an exact move_to destination.",
            "unknown_mailbox")
    return matches[0]


def _bound(value):
    if value is not None:
        try:
            stamp = datetime.fromisoformat(value)
        except ValueError as error:
            raise TriageError("invalid_input", "Use an ISO timestamp with a time zone.") from error
        require(stamp.tzinfo is not None, "Use ISO timestamps with a time zone.")
        return stamp


def _select(folder, *, ids=None, sender_exact=None, subject_prefix=None, subject_contains=None,
            subject_excludes=None, unread=False, flagged=False, has_attachment=None,
            after=None, before=None, older_than_days=None):
    for value in (sender_exact, subject_prefix):
        require(value is None or value.strip(), "Filters must not be blank.")
    for words in (subject_contains, subject_excludes):
        require(words is None or (words and all(w.strip() for w in words)), "Supply nonblank terms.")
    if ids is not None:
        require(0 < len(ids) <= MAX_TOTAL and all(i.isascii() and i.isdecimal()
                and len(i) <= 19 and 0 < int(i) < 2**63 and str(int(i)) == i for i in ids),
                f"Supply 1..{MAX_TOTAL} positive decimal message IDs.")
        require(len(set(ids)) == len(ids), "Duplicate message IDs.")
    require(ids or sender_exact or subject_prefix or subject_contains,
            "Select explicit IDs, an exact sender, a subject prefix or required terms.")
    start, end = _bound(after), _bound(before)
    if older_than_days is not None:
        require(1 <= older_than_days <= 36500, "older_than_days must be 1..36500.")
        cutoff = plans.utcnow() - timedelta(days=older_than_days)
        end = min(end, cutoff) if end else cutoff
    require(not start or not end or start < end, "The date window is empty.")
    matches = []
    examined = 0
    groups = [ids[i:i+MAX_IDS] for i in range(0, len(ids), MAX_IDS)] if ids else [None]
    for group in groups:
        rows = folder.read(INDEX, ids=group, sender=sender_exact,
                           after=start.isoformat() if start else None,
                           before=end.isoformat() if end else None)
        examined += len(rows)
        for row in rows:
            title = row["subject"].casefold()
            if subject_prefix and not title.startswith(subject_prefix.casefold()):
                continue
            if not all(word.casefold() in title for word in subject_contains or []):
                continue
            if any(word.casefold() in title for word in subject_excludes or []):
                continue
            if any(v is not None and row[k] != v for k, v in
                   (("unread", unread), ("flagged", flagged), ("has_attachment", has_attachment))):
                continue
            matches.append(row)
            require(len(matches) <= MAX_TOTAL, "Narrow the selection to 2,000 messages.",
                    "selection_too_large")
    require(ids is None or len(matches) == len(ids),
            "Some IDs were missing, outside the folder or protected. Review the selection again.",
            "selection_changed")
    require(matches, "No eligible messages.", "empty_selection")
    return matches, examined - len(matches)


def _freeze(source, origin, rows):
    result = []
    for first in range(0, len(rows), MAX_IDS):
        block = rows[first:first+MAX_IDS]
        states = source.triage_snapshot([int(row["id"]) for row in block])
        for row in block:
            rid = int(row["id"])
            s = states.get(rid)
            require(s and not s["deleted"] and s["mailbox_url"] == origin["url"]
                    and s["gmid"] and s["mid_header"] and s["gmid"] == row["_gid"]
                    and bool(s["read"]) != row["unread"] and s["flagged"] == row["flagged"],
                    "Message identity or state unavailable. Refresh and review.", "selection_changed")
            triage._as_literal(s["mid_header"])
            result.append(PlanMessage(
                rowid=rid, account=origin["account"], scheme=scheme(origin["url"]),
                mailbox=origin["mailbox"], mailbox_rowid=origin["mailbox_rowid"],
                subject=row["subject"], from_addr=row["from_addr"], date=row["date"],
                unread=row["unread"], message_id_header=s["mid_header"],
                global_message_id=s["gmid"],
                pre={**{k: s[k] for k in ("read", "flagged", "flag_color")},
                     "has_attachment": row["has_attachment"]}))
    require(len({m.global_message_id for m in result}) == len(result)
            and len({m.message_id_header for m in result}) == len(result),
            "Ambiguous message identities. Narrow the selection.", "selection_changed")
    return result


def create(source, account, mailbox, action="archive", destination=None, *,
           reverse_of=None, **filters):
    require(account.strip() and mailbox.strip(), "Account and mailbox are required.")
    require(hasattr(source, "move_locations") and hasattr(source, "resolve_mailbox"),
            "This source does not support batch moves.", "unsupported_source")
    if action == "archive":
        require(destination is None, "Archive resolves its own destination.")
        destination = _archive(source, account)
    else:
        require(action == "move_to" and destination and destination.strip(),
                "Use archive or move_to with a destination.")
    trash = {"trash", "bin", "deleted messages", "deleted items", "已删除邮件",
             "已刪除郵件", "废纸篓", "垃圾桶", "已删除", "已刪除"}
    require(destination.rsplit("/", 1)[-1].casefold() not in trash,
            "Use triage_plan_delete for Trash.", "destructive_action")
    origin = _box(source, account, mailbox)
    target = _box(source, account, destination)
    require(origin["mailbox_rowid"] != target["mailbox_rowid"], "Already in destination.", "noop_move")
    require(scheme(origin["url"]) == scheme(target["url"]), "Mailbox types differ.")
    folder = Folder(source, account, mailbox)
    rows, excluded = _select(folder, **filters)
    messages = _freeze(source, origin, rows)
    if reverse_of:
        previous = {m.global_message_id: m for m in reverse_of.messages}
        for message in messages:
            old = previous.get(message.global_message_id)
            require(old and old.message_id_header == message.message_id_header
                    and old.subject == message.subject and _same_sender(old, message.from_addr)
                    and old.date == message.date and _same_flags(old, message.pre),
                    "Message changed during restore planning.", "selection_changed")
    now = plans.utcnow()
    cap = min(200, config.triage_max_messages())
    require(cap > 0, "Batch moves are disabled.")
    actions = [PlanAction("move_to", destination)]
    plan = Plan(id=plans.new_id(now), created_at=plans.iso(now),
                expires_at=plans.iso(now + timedelta(seconds=config.triage_ttl_seconds())),
                status="batch_ready", query={"origin": origin, "batch_size": cap,
                "excluded_count": excluded, "action": action}, actions=actions,
                target=target, messages=messages, summary=summary(messages, actions, target))
    observations = _observe(source, plan)
    require(all(state == "ready" for state, _ in observations.values()),
            "A message changed or already exists in the destination.", "selection_changed")
    plans.gc()
    plans.save(plan)
    audit.emit("plan_create", outcome="created", operation_id=plan.id, plan_id=plan.id,
               summary=plan.summary, detail={"count": len(messages), "target": target,
               "actions": [{"action": "move_to", "mailbox": destination}]})
    return _report(plan, observations, 0, 20)


def _same_sender(message, current):
    """EWS may drop or repeat the literal address as its own display name."""
    original = message.from_addr
    if original == current:
        return True
    if not original or not current or message.scheme != "ews":
        return False
    # Only accept the two renderings produced by domain.mail.mailbox.
    # EWS also changes ASCII case. No Unicode folding or arbitrary display names.
    bare, rendered = sorted((original, current), key=len)
    return bool(bare.isascii() and rendered.isascii() and bare.isprintable()
                and re.fullmatch(r'[^@<>"\\,;\s]+@[^@<>"\\,;\s]+', bare)
                and rendered.lower() == f'"{bare}" <{bare}>'.lower())


def _same_flags(message, row, *, skip_attachment=False):
    # Mail may reset the dormant color on an unflagged message.
    return all(row[key] == value for key, value in message.pre.items()
               if (key != "flag_color" or message.pre["flagged"])
               and (key != "has_attachment" or not skip_attachment))


def _observe(source, plan, subset=None):
    """Require one identity across both folders; a new destination ROWID is OK."""
    origin, target = plan.query["origin"], plan.target
    for folder in (origin, target):
        require(_box(source, folder["account"], folder["mailbox"]) == folder,
                "Folder identity changed. Review a new plan.", "selection_changed")
    selected = plan.messages if subset is None else subset
    records = defaultdict(list)
    for i in range(0, len(selected), MAX_IDS):
        keys = [m.global_message_id for m in selected[i:i+MAX_IDS]]
        for row in source.move_locations(keys, origin["mailbox_rowid"], target["mailbox_rowid"]):
            records[row["gmid"]].append(row)
    observed = {}
    for m in selected:
        rows = records[m.global_message_id]
        state = "duplicate" if len(rows) > 1 else "changed"
        current_id = None
        if len(rows) == 1:
            row = rows[0]
            at_target = row["mailbox_rowid"] == target["mailbox_rowid"]
            same_sender = (m.from_addr == row["from_addr"] or
                           (at_target and _same_sender(m, row["from_addr"])))
            lag = (at_target and m.scheme == "ews" and m.pre["has_attachment"]
                   and row["has_attachment"] == 0)
            if (m.message_id_header == row["mid_header"] and m.subject == row["subject"]
                    and same_sender and m.date == row["date"]
                    and _same_flags(m, row, skip_attachment=lag)):
                current_id = row["rowid"]
                if at_target:
                    state = "attachment_pending" if lag else "moved"
                elif current_id == m.rowid:
                    state = "ready"
        observed[m.rowid] = state, current_id
    return observed


def _load(plan_id):
    try:
        plan = plans.load(plan_id)
    except plans.UnknownPlanId:
        plan = None
    require(plan and "batch_size" in plan.query, "Unknown batch plan.", "plan_not_found")
    return plan


def _classify(plan, observations):
    attempted = set((plan.result or {}).get("attempted", []))
    for mid, (position, _) in observations.items():
        if position == "duplicate":
            yield mid, "duplicate"
        elif mid in attempted:
            yield mid, "verified" if position == "moved" else "pending"
        else:
            yield mid, "ready" if position == "ready" else "changed"


def _report(plan, observations, offset, limit):
    require(offset >= 0 and 1 <= limit <= 200, "Use offset >= 0 and limit 1..200.")
    result = plan.result or {}
    states = dict(_classify(plan, observations))
    counts = Counter(states.values())
    count = len(plan.messages)
    page = plan.messages[offset:offset+limit]
    messages = []
    for m in page:
        item = dict(id=str(m.rowid), subject=m.subject[:200], sender=m.from_addr[:200],
                    date=m.date, unread=m.unread, flagged=bool(m.pre["flagged"]),
                    state=states[m.rowid])
        if states[m.rowid] == "pending" and observations[m.rowid][0] == "attachment_pending":
            item["attachment_pending"] = True
        messages.append(item)
    status = plan.status
    if status == "applied" and counts["verified"] != count:
        status = "drift"
    if status in ("batch_ready", "batch_running") and plans.utcnow() > datetime.fromisoformat(plan.expires_at):
        status = "expired"
    return dict(plan_id=plan.id, status=status, account=plan.target["account"],
                mailbox=plan.query["origin"]["mailbox"], destination=plan.target["mailbox"],
                expires_at=plan.expires_at, count=count, excluded_count=plan.query["excluded_count"],
                batches=ceil(count / plan.query["batch_size"]), batch_size=plan.query["batch_size"],
                verified=counts["verified"], pending=counts["pending"], changed=counts["changed"],
                remaining=counts["ready"], duplicates=counts["duplicate"],
                last_error="duplicate_identity" if counts["duplicate"] else result.get("last_error"),
                osascript_ms=result.get("osascript_ms", 0), duration_ms=result.get("duration_ms", 0),
                scripts=result.get("scripts", 0),
                messages=messages,
                next_offset=offset+len(page) if offset+len(page)<count else None)


def status(source, plan_id, offset=0, limit=20):
    plan = _load(plan_id)
    return _report(plan, _observe(source, plan), offset, limit)


class _AttachmentWait:
    """One bounded read-only wait budget shared by all chunks in this apply."""

    def __init__(self):
        self.unsettled = set()
        self.remaining = 45.0 if (config.triage_verify_interval() > 0
                                  and config.triage_verify_polls() > 1) else 0.0

    def settle(self, source, plan, messages, seen, *, final=False):
        # Probe for a delayed drop only once per plan. A clean chunk stays fast.
        if not final and not any(s == "attachment_pending" for s, _ in seen.values()):
            return self.checked(seen)
        start = monotonic()
        stable = 0
        while self.remaining > 0:
            states = {s for s, _ in seen.values()}
            if not states <= {"moved", "attachment_pending"}:
                break
            self.unsettled.update(mid for mid, (state, _) in seen.items()
                                  if state == "attachment_pending")
            stable = stable + 1 if states == {"moved"} else 0
            left = self.remaining - (monotonic() - start)
            if stable >= 3 or left <= 0:
                break
            sleep(min(1.0 if stable else 2.0, left))
            seen = _observe(source, plan, messages)
        self.remaining = max(0.0, self.remaining - (monotonic() - start))
        if stable >= 3:
            self.unsettled.difference_update(seen)
        return self.checked(seen)

    def checked(self, seen):
        # A single positive sample at the deadline must not finalize the plan.
        for mid in self.unsettled.intersection(seen):
            if seen[mid][0] == "moved":
                seen[mid] = "attachment_pending", seen[mid][1]
        return seen


def _verify_chunk(source, plan, chunk, wait):
    # Most index commits land just after the Apple event. Probe early,
    # keeping the configured total retry window for slower stores.
    interval = max(0, config.triage_verify_interval())
    deadline = monotonic() + interval * max(0, config.triage_verify_polls() - 1)
    delay = 0.05
    while True:
        seen = wait.settle(source, plan, chunk, _observe(source, plan, chunk))
        if all(s == "moved" for s, _ in seen.values()):
            return True
        left = deadline - monotonic()
        if left <= 0:
            return False
        sleep(min(delay, interval, left))
        delay *= 2


def apply(source, plan_id, resume=False):
    _load(plan_id)
    with plans.own_batch(plan_id) as owned:
        require(owned, "Batch already running.", "plan_claimed")
        plan = _load(plan_id)
        if plan.status == "applied":
            return _report(plan, _observe(source, plan), 0, 20)
        require(plan.status in ("batch_ready", "batch_running"),
                "Review a new plan.", "plan_expired")
        require(plans.utcnow() <= datetime.fromisoformat(plan.expires_at),
                "Plan expired. Review a fresh selection.", "plan_expired")
        require(plan.status == "batch_ready" or resume,
                "Check batch status, then set resume=true for unattempted messages.", "plan_claimed")
        return _run(source, plan)


def _run(source, plan):
    started = monotonic()
    progress = plan.result or dict(attempted=[], scripts=0, osascript_ms=0, duration_ms=0)
    plan.result = progress
    observations = _observe(source, plan)
    states = dict(_classify(plan, observations))
    if "pending" in states.values() or "duplicate" in states.values():
        progress["last_error"] = "pending_verification"
        return _report(plan, observations, 0, 20)
    require("changed" not in states.values(), "Selection changed. Review a new plan.", "selection_changed")
    remaining = [m for m in plan.messages if states[m.rowid] == "ready"]
    cap = min(plan.query["batch_size"], config.triage_max_messages())
    require(cap > 0, "Batch moves disabled.")
    # A grouped EWS move can look successful before Exchange reconciles
    # its cache. Only local stores get a single predicate move. For EWS,
    # amortize process startup while issuing one guarded event per item.
    provider = scheme(plan.target["url"])
    wait = _AttachmentWait()
    grouped = provider == "local"
    chunk_size = {"local": 50, "ews": 25}.get(provider, 10)
    plan.status = "batch_running"
    progress["last_error"] = None
    for start in range(0, len(remaining), cap):
        batch = remaining[start:start+cap]
        for pos in range(0, len(batch), chunk_size):
            chunk = batch[pos:pos+chunk_size]
            if any(s != "ready" for s, _ in _observe(source, plan, chunk).values()):
                progress["last_error"] = "selection_changed"
                break
            # Publish intent BEFORE the event. A lost response can never cause a replay.
            progress["attempted"].extend(m.rowid for m in chunk)
            progress["scripts"] += 1
            plans.save(plan)
            outcome, elapsed = mail_moves.move_chunk(plan, chunk, grouped=grouped)
            progress["osascript_ms"] += elapsed
            if not _verify_chunk(source, plan, chunk, wait):
                progress["last_error"] = outcome if outcome != "ok" else "pending_verification"
                break
        if progress["last_error"]:
            break
    # Catch delayed index reinsertion and duplicate rows before reporting success.
    # A fresh read still cannot certify the remote server has committed.
    if provider == "ews" and remaining and not progress["last_error"]:
        sleep(min(1.0, max(0.0, config.triage_verify_interval())))
    observations = _observe(source, plan)
    if (provider == "ews" and remaining and not progress["last_error"]
            and any(m.pre["has_attachment"] for m in plan.messages)):
        observations = wait.settle(source, plan, plan.messages, observations, final=True)
    observations = wait.checked(observations)
    counts = Counter(s for _, s in _classify(plan, observations))
    progress.update(planned=len(plan.messages), verified=counts["verified"],
                    acted=len(progress["attempted"]),
                    duration_ms=progress["duration_ms"] + round(1000 * (monotonic()-started)))
    if counts["verified"] == len(plan.messages):
        progress["last_error"] = None
        plans.finish(plan, "applied", progress)
    else:
        progress["last_error"] = progress["last_error"] or "pending_verification"
        plans.save(plan)
        audit.emit("plan_progress", outcome="paused", operation_id=plan.id, plan_id=plan.id,
                   detail={"verified": counts["verified"], "pending_count": counts["pending"],
                           "duplicates": counts["duplicate"], "changed": counts["changed"]})
    return _report(plan, observations, 0, 20)


def restore(source, plan_id):
    """Make a new reviewable reverse plan. Never auto-apply an undo."""
    plan = _load(plan_id)
    require(plan.status == "applied", "Only completed moves can be reversed.")
    seen = _observe(source, plan)
    require(all(s == "moved" for s, _ in seen.values()),
            "Messages changed after the move. Review them individually.", "selection_changed")
    return create(source, plan.target["account"], plan.target["mailbox"], action="move_to",
                  destination=plan.query["origin"]["mailbox"], reverse_of=plan,
                  ids=[str(i) for _, i in seen.values()], unread=None, flagged=None)
