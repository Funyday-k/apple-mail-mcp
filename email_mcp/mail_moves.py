"""Guarded, same-folder Apple Mail moves. No direct writes to Mail's index."""
from __future__ import annotations

import subprocess
from time import monotonic

from . import triage
from .plans import Plan, PlanMessage


def render_move(plan: Plan, messages: list[PlanMessage], *, grouped: bool) -> str:
    """Resolve and check every message before the first move event."""
    first = messages[0]
    target = plan.target
    if (not target or (grouped and first.scheme != "local") or target["account"] != first.account
            or triage._scheme(target["url"]) != first.scheme
            or first.mailbox == target["mailbox"]
            or any(not m.message_id_header or (m.account, m.mailbox, m.scheme) !=
                   (first.account, first.mailbox, first.scheme) for m in messages)):
        raise ValueError("Expected one guarded, same-account move")
    box = triage._mailbox_specifier
    lines = ['tell application "Mail"',
             f'    set srcBox to {box(first.scheme, first.account, first.mailbox)}',
             f'    set dstBox to {box(first.scheme, first.account, target["mailbox"])}',
             '    considering case']
    refs = []
    for i, m in enumerate(messages):
        ref = f"itemRef{i}"
        refs.append(ref)
        mid = triage._as_literal(m.message_id_header)
        lines.extend([
            f'        set {ref} to «class mssg» id {int(m.rowid)} of srcBox',
            f'        set hdr to message id of {ref}',
            f'        if hdr is not {mid} and hdr is not ("<" & {mid} & ">") then return "MISMATCH"',
        ])
    lines.append('    end considering')
    if grouped and len(refs) > 1:
        predicate = " or ".join(f"id is {int(m.rowid)}" for m in messages)
        lines.append(f"    move (every «class mssg» of srcBox whose {predicate}) to dstBox")
    else:
        lines.extend(f'    move {ref} to dstBox' for ref in refs)
    lines.extend(['    return "OK"', 'end tell'])
    return '\n'.join(lines)


def move_chunk(plan: Plan, messages: list[PlanMessage], *, grouped: bool) -> tuple[str, int]:
    script = render_move(plan, messages, grouped=grouped)
    started = monotonic()
    try:
        proc = triage._run_osascript(script, timeout=triage._auto_timeout(len(messages)))
        status = {"OK": "ok", "MISMATCH": "mid_mismatch"}.get(
            proc.stdout.strip(), "script_error") if proc.returncode == 0 else "script_error"
    except subprocess.TimeoutExpired:
        status = "timeout"
    except OSError:
        status = "unavailable"
    return status, round((monotonic() - started) * 1000)
