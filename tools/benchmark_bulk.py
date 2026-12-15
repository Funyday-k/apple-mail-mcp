"""Local read-only, paired MCP benchmark. Print aggregate metrics only."""
import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import tempfile
from collections import Counter
from contextlib import asynccontextmanager
from pathlib import Path
from time import perf_counter

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
ENVELOPE = ["id", "from_addr", "to", "cc", "subject", "date", "thread_id", "unread", "has_attachment"]
DETAIL = ["flagged", "attachment_count", "attachment_types", "is_reply"]
BODY = ["body_text", "body_html"]


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True).encode()).digest()


class Meter:
    def __init__(self, session, scope):
        self.session = session
        self.scope = scope
        self.records = {}

    async def call(self, phase, name, **args):
        if name not in {"get_emails_batch", "search_emails", "get_emails_bulk",
                        "search_emails_bulk", "mailbox_overview", "mailbox_changes"}:
            raise RuntimeError("Not a read tool")
        if name != "get_emails_batch":
            args.update(self.scope)
        t = perf_counter()
        reply = await self.session.call_tool(name, args, read_timeout_seconds=240)
        if reply.is_error:
            raise RuntimeError(f"{name} failed, response withheld")
        data = reply.structured_content or json.loads(reply.content[0].text)
        elapsed = perf_counter() - t
        if data.get("ok") is False or data.get("errors"):
            raise RuntimeError(f"{name} returned errors")
        m = self.records.setdefault(phase, {"calls": 0, "seconds": 0.0, "text_bytes": 0})
        m["calls"] += 1
        m["seconds"] += elapsed
        m["text_bytes"] += sum(len(c.text.encode()) for c in reply.content if c.type == "text")
        return data

    async def pages(self, phase, name, **kwargs):
        rows = []
        offset = 0
        while True:
            data = await self.call(phase, name, offset=offset, **kwargs)
            rows.extend(data["results"])
            offset = data["next_offset"]
            if offset is None:
                return rows
            if offset != len(rows):
                raise RuntimeError("Invalid pagination")


@asynccontextmanager
async def connection(args, temp, checkout=None):
    env = {"EMAIL_MCP_READ_ONLY": "1", "PYTHONDONTWRITEBYTECODE": "1",
           "EMAIL_MCP_STATE_DIR": str(temp / "baseline"),
           "APPLE_MAIL_BULK_CACHE": str(temp / ("cache" if checkout == ROOT else "previous-cache"))}
    if os.environ.get("EMAIL_MCP_MAIL_DIR"):
        env["EMAIL_MCP_MAIL_DIR"] = os.environ["EMAIL_MCP_MAIL_DIR"]
    command = [sys.executable, "-m", "email_mcp.bulk_server"] if checkout else [args.original]
    # Measure only the server child. Its pipes pass straight through the supervisor.
    usage_path = temp / "usage.json"
    wrapper = """
import json, os, subprocess, sys
child = subprocess.Popen(sys.argv[2:])
_, status, usage = os.wait4(child.pid, 0)
child.returncode = os.waitstatus_to_exitcode(status)
with open(sys.argv[1], "w") as output:
    json.dump(dict(cpu_seconds=usage.ru_utime + usage.ru_stime,
                   peak_mib=usage.ru_maxrss / (1048576 if sys.platform == "darwin" else 1024)), output)
sys.exit(child.returncode)
"""
    params = StdioServerParameters(command=sys.executable,
                                   args=["-c", wrapper, str(usage_path), *command],
                                   cwd=checkout or temp, env=env)
    async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
        await session.initialize()
        await session.list_tools()
        meter = Meter(session, {"account": args.account, "mailbox": args.mailbox})
        yield meter
    meter.usage = json.loads(usage_path.read_text())
    usage_path.unlink()


def canonical(row, fields):
    return tuple(fingerprint(row[key]) for key in fields)


async def baseline(meter, pattern):
    found = []
    while True:
        page = (await meter.call("index", "search_emails", limit=500, offset=len(found)))["results"]
        found.extend(page)
        if len(page) < 500:
            break
    ids = [x["id"] for x in found]
    if len(ids) != len(set(ids)) or not ids:
        raise RuntimeError("Duplicate IDs or empty baseline")
    result = {x["id"]: canonical(x, ENVELOPE) for x in found}
    for n in range(0, len(ids), 50):
        data = await meter.call("metadata", "get_emails_batch", ids=ids[n:n+50], view="metadata")
        for x in data["emails"]:
            hdr = {k.lower(): v for k, v in x["headers"].items()}
            detail = dict(flagged=x["flags"]["flagged"], attachment_count=len(x["attachments"]),
                          attachment_types=[p["mime"] for p in x["attachments"]],
                          is_reply=bool(hdr.get("references") or hdr.get("in-reply-to")))
            result[x["ref"]["id"]] += canonical(detail, DETAIL)
    subset = [x["id"] for x in found if pattern.fullmatch(x["subject"].strip())]
    bodies = {}
    for n in range(0, len(subset), 50):
        data = await meter.call("body", "get_emails_batch", ids=subset[n:n+50], view="full")
        for x in data["emails"]:
            bodies[x["ref"]["id"]] = canonical(x, BODY)
    if any(len(v) != len(ENVELOPE+DETAIL) for v in result.values()) or len(bodies) != len(subset):
        raise RuntimeError("Baseline incomplete")
    return result, bodies


def compare(rows, reference, keys):
    got = {x["id"]: canonical(x, keys) for x in rows}
    diffs = Counter()
    for k in got.keys() & reference.keys():
        for field, v, expected in zip(keys, got[k], reference[k]):
            if v != expected:
                diffs[field] += 1
    return dict(count=len(rows), duplicate=len(rows)-len(got),
                id_difference=len(got.keys() ^ reference.keys()), fields=dict(diffs))


async def enhanced(meter, reference, bodies, checkpoint=None):
    rows = await meter.pages("metadata", "search_emails_bulk", fields=ENVELOPE+DETAIL, limit=10000)
    checks = {"metadata": compare(rows, reference, ENVELOPE+DETAIL),
              "coverage": dict(Counter(x["coverage"] for x in rows))}
    if bodies:
        got = await meter.pages("body", "get_emails_bulk", ids=list(bodies), view="full")
        checks["body"] = compare(got, bodies, BODY)
    index = await meter.pages("index_only", "search_emails_bulk", fields=ENVELOPE, limit=10000)
    checks["index_only"] = compare(index, reference, ENVELOPE)
    result = await meter.call("overview", "mailbox_overview", attachment_details=True)
    checks["overview"] = {k: result[k] for k in ("total", "flagged", "unread", "with_attachments",
                                                  "image_only", "replies", "stats")}
    delta = await meter.call("sync", "mailbox_changes", since=checkpoint)
    checks["changes"] = {k: len(delta[k]) for k in ("added", "modified", "removed")}
    return checks, delta["checkpoint"]


async def run(args):
    for i in range(args.rounds):
        with tempfile.TemporaryDirectory() as folder:
            temp = Path(folder)
            async with connection(args, temp) as old:
                reference, bodies = await baseline(old, re.compile(args.subject))
            print(json.dumps(dict(run=i+1, mode="original", metrics=old.records, usage=old.usage,
                                  records=len(reference), bodies=len(bodies))), flush=True)
            versions = [("hybrid", ROOT)]
            if args.previous:
                versions.append(("previous", args.previous.resolve()))
            if i % 2:
                versions.reverse()
            for label, checkout in versions:
                token = None
                for mode in ("cold", "warm"):
                    async with connection(args, temp, checkout) as new:
                        checks, token = await enhanced(new, reference, bodies, token)
                    print(json.dumps(dict(run=i+1, mode=label + "_" + mode, metrics=new.records,
                                          usage=new.usage, checks=checks)), flush=True)
                    for part in ("index_only", "metadata", "body"):
                        v = checks.get(part)
                        if v and (v["fields"] or v["id_difference"] or v["duplicate"]):
                            raise RuntimeError("Comparison failed; check live drift and field differences")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--mailbox", required=True)
    parser.add_argument("--original", required=True, help="Absolute path to the original executable")
    parser.add_argument("--subject", default="(?!)", help="Full-match regex for optional body cohort")
    parser.add_argument("--previous", type=Path, help="Trusted checkout of a previous bulk revision")
    parser.add_argument("--rounds", type=int, default=1)
    asyncio.run(run(parser.parse_args()))
