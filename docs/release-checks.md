# Standard server release checks

[The RC runner](../tools/rc_runner.py) follows the 19 phases below to check
the [standard server contract](protocol.md). Each phase specifies its
environment, acceptance criteria and any manual steps. The runner’s `PLAN` registry
defines the phases. Keep the table below in sync with it. The test suite checks that they agree.

Sections: 1 the two lanes · 2 the Sentinel · 3 the phases P01–P19 ·
4 running it · 5 what "passed" means.

---

## 1. The two lanes

The RC has to prove two different things, and they do not fit in one
environment.

**The sandbox lane** answers *"does a stranger's Mac work?"* It runs in
a throwaway `$HOME` with a freshly installed wheel, its own
`~/.email-mcp` tree, its own identities, its own launchd agents. The one
thing it borrows from reality is the mail: the real Mail store is
attached through `EMAIL_MCP_MAIL_DIR` and only ever read. Nothing in the
sandbox lane is allowed to name the real state root — the runner refuses
such a command outright (`UnsafeAction`) rather than trusting the phase
body to have been careful.

**The prod lane** answers *"does it work here, on the real estate?"* It
operates the operator's actual install: real identities, real Graph
tokens, real agents, real Mail. Every send in this lane is self-only.
The prod lane exists because the sandbox cannot prove the things that
only a real account has — an Exchange deferred draft, a lid-closed
delivery, a full non-stale index, an FDA revocation.

Lane `both` means the phase runs its own comparison across the two: the
same verb, twice, with different expectations (P04 indexes with
`--limit` in the sandbox and asserts fullness in prod).

## 2. The Sentinel

Sandbox launchd actions share the per-user label space with the prod
agents. A sandbox phase that boots out `com.email-mcp.dispatcher` does
not have to *name* the operator's dispatcher to kill it — there is only
one. That single fact is why the RC carries a witness.

Before any phase runs, the Sentinel takes:

- a **sha256 + mode manifest** of every path under the real
  `~/.email-mcp` (symlinks recorded, never followed), and
- the **state of every prod launchd label** (`com.email-mcp.dispatcher`,
  `com.email-mcp.fts`, and the obsolete dispatcher label checked by P15), read
  through `launchctl print`, digested with the volatile fields (pid,
  run count, exit code) stripped so ordinary ticking is not drift.

After the pass it takes both again and says exactly what changed. It
distinguishes the churn a run legitimately produces — the ledger gains
an event per mutation, the spool moves manifests between states, the
index rebuilds, plans are written and GC'd, a Graph send rotates its
token cache, the dispatcher appends to its own log when the pass hands
it work — from anything that touched `identities.toml`, `meta.json`,
an unknown new file, or the agents. A *removed* token cache is always
material, even though rewriting one is routine.

Three rules make the witness load-bearing rather than decorative:

1. **It refuses to start if it cannot read the state.** An absent tree,
   an unreadable subdirectory, a chmod-000 file: the run does not begin
   (exit 3). An RC that cannot see the estate it might damage has no
   business running.
2. **`--no-sentinel` may not be combined with `--execute`.** Planning
   without a witness is fine; acting without one is a usage error.
3. **A resumed pass compares against the ORIGINAL baseline.** Drift a
   crashed pass caused cannot be laundered by re-capturing.

P16 raises the bar for itself: its claim is that uninstall + purge leave
the real estate byte-identical, so it is verified in *strict* mode with
zero expected churn allowed, immediately after it runs.

## 3. The phases

Lane: `sandbox` · `prod` · `both`. Mode: `auto` (the runner asserts) ·
`MANUAL` (a human answers, and an unattended run records the step
PENDING rather than inventing a verdict).

| # | Phase | Lane | Mode | Acceptance criterion |
|---|---|---|---|---|
| **P01** | wheel install | sandbox | auto | The built wheel installs into the sandbox `$HOME` and `apple-mailbox-mcp version` reports the wheel's version — not the repo working tree's. |
| **P02** | scripted setup | sandbox | auto | `apple-mailbox-mcp setup`, driven from a fixture answer file, leaves a 0700 tree with a 0600 `identities.toml`, leaves the FTS index unbuilt, writes no secret VALUE anywhere, and prints an MCP config whose entry point is absolute. |
| **P03** | doctor | both | auto | Every check green in the sandbox. In prod, doctor reports the real estate healthy — and for anything it isn't, the failure names a concrete fix (a command or a Settings pane), per contract §2. |
| **P04** | index | both | auto | Sandbox: `fts --build --limit N` completes and its documents are searchable. Prod: `fts --status` is fresh and error-free, and every un-indexed doc is EXPLAINED by an absent local body — "full" cannot mean `missing == 0` on a real Mac, where Mail keeps some folders' bodies server-side (this estate's Exchange `Sent.mbox` holds only an `Info.plist`). A doc whose `.emlx` IS on disk yet went un-indexed fails the phase; that is the only indexing failure the count can hide. |
| **P05** | wire-level search/read | sandbox | auto | Driven through a real **MCP client subprocess** over stdio, not in-process: `search_emails` and `get_email` return contract envelopes, and no exception ever reaches the wire (contract §7). |
| **P06** | send | both | auto | A self-only send delivers on each lane and its Message-ID is found in the store afterwards. Both lanes, because delivery is the one claim a fake store cannot make. |
| **P07** | schedule via launchd, then cancel | sandbox | auto | `schedule_email` freezes a spool entry; the dispatcher agent ticks and delivers it; a second entry is cancelled with `cancel_scheduled` and lands in `cancelled/` with its manifest intact. |
| **P08** | schedule via graph | prod | auto | A Graph-executor schedule lands as a deferred draft in the real tenant (`PidTagDeferredSendTime`), and cancelling removes it cleanly. Prod-only: there is no sandbox tenant. |
| **P09** | lid-closed delivery | prod | **MANUAL** | Check delivery with the lid closed. Compare the delivered message’s Date header with the scheduled UTC time and record when the lid closed. |
| **P10** | triage plans | sandbox | auto | Plan → apply for move and flag, verified against the store (not against the tool's own report), and the audit event carries the plan's summary line — the one that must outlive plan GC. |
| **P11** | trash plan | sandbox | auto | `triage_plan_delete` → apply lands exactly the planned messages in Trash, verified against the store; nothing outside the plan moves. |
| **P12** | audit inspection | both | auto | Exactly **one** audit event per mutation this run performed, no more and no fewer, and every event threads to its `operation_id` — the plan ids, spool ids and Message-IDs minted earlier in the pass are all findable in one `audit` call. |
| **P13** | failure matrix FM1-FM10 | sandbox | auto | Ten injected failures, each producing its coded envelope and losing no mail. See the matrix below. |
| **P14** | permission revoke / regrant | prod | **MANUAL** | With Full Disk Access revoked, doctor names the exact fix rather than crashing; after regrant every check is green again. Evidence: the doctor output from both sides. |
| **P15** | state migration | sandbox | auto | The installed wheel migrates an unmarked directory containing a minimal queued message. Repair removes a stale agent file and tightens permissions. The dispatcher delivers once to a local file with the original Message-ID. |
| **P16** | uninstall + purge | sandbox | auto (strict) | `apple-mailbox-mcp uninstall` removes the sandbox agents and token caches and purges its tree; the Sentinel then proves, in strict mode, that the real estate is byte-identical and the prod agents untouched. |
| **P17** | teardown | prod | auto | The prod agents are re-bootstrapped and the dispatcher is **observed to tick within 90 s** — the run is not over because the runner said so, it is over because the real dispatcher ran again. |
| **P18** | fresh macOS user account walk | prod | **MANUAL, once** | A brand-new macOS account reaches a working read-only server in under 15 minutes with no archaeology — the roadmap's lifecycle claim, tested by the only honest method. Recorded once; later passes skip it. |
| **P19** | drafts | prod | **MANUAL** | `create_draft` files a draft into the identity's own Drafts via the Graph lane — verified by the three-legged readback (isDraft / our internetMessageId / the drafts folder) re-read through the shipped seams, and the stored parts are base64 (OWA's editor mangles quoted-printable — measured 2026-08-02); an identity WITHOUT a declared drafts lane refuses `draft_unsupported` and files nothing. The human half: open the draft in OWA/the phone, edit, hand-send, confirm rendering — how round 1 caught the QP bug. |

### The failure matrix (P13)

| | Injection | Expected |
|---|---|---|
| FM1 | `kill -9` mid-FTS-build | the index is rebuildable, no partial rows served, doctor names it |
| FM2 | `kill -9` mid-dispatcher | the in-flight spool entry is recoverable; no double send |
| FM3 | the at-most-once window | **DEMONSTRATED, not reconciled** — the window where a delivery may be lost rather than duplicated is exhibited and its size measured. Exactly-once delivery is not guaranteed |
| FM4 | corrupt spool manifest | coded envelope, entry parked, siblings unaffected |
| FM5 | corrupt FTS db | search degrades to snippet-only, doctor offers the rebuild |
| FM6 | corrupt ledger line | `audit` skips the line and reports `skipped_lines`; the ledger keeps serving |
| FM7 | duplicate `triage_apply` of one plan | idempotent per contract §4; no second mutation, no second event |
| FM8 | chmod 000 on the state tree, then `doctor --fix` | the repair is proven **in anger**, not in a unit test |
| FM9 | token cache removed | a coded auth failure with a fix, never a traceback |
| FM10 | Mail.app quit mid-operation | coded `mail_unavailable`, nothing half-applied |

## 4. Running it

```
tools/rc_runner.py                       # dry run: prints the plan, does nothing
tools/rc_runner.py --list                # the plan table, no state read at all
tools/rc_runner.py --execute             # the real pass (the only opt-in)
tools/rc_runner.py --execute --phase P05-P09
tools/rc_runner.py --execute --resume    # continue the newest journal
tools/rc_runner.py --execute --interactive   # answer MANUAL steps at the prompt
tools/rc_runner.py --soak-report         # per-phase pass rate across all runs
```

### How to run an RC pass

1. **Dry-run first** — a bare `tools/rc_runner.py`. All nineteen phases
   print their complete command-and-file plan and the pass exits 0 with
   `15 dry · 4 manual-pending`; anything else is a bug to fix before
   going live.
2. **Then `--execute`, with a human at the machine** —
   `tools/rc_runner.py --execute --interactive --mail-dir ~/Library/Mail`.
   `--mail-dir` is what attaches the real Mail store read-only to the
   sandbox lane (`EMAIL_MCP_MAIL_DIR`, §1); without it the sandbox
   phases face an empty store. `--interactive` answers the four MANUAL
   gates (P09, P14, P18, P19) at the prompt — unattended they record
   PENDING and the run exits 5.
3. **Phase selectors** narrow a pass without reordering it — `--phase
   P05`, `--phase P03,P07`, `--phase P05-P09`; `--lane sandbox|prod`
   keeps one lane's phases plus the `both` ones.
4. **The report path** is `docs/rc-report-<date>.md` (override with
   `--report <path>`) and takes effect only under `--execute` — a dry
   run renders the same report to stdout and writes no file.

**Dry-run is the default.** Without `--execute` the runner spawns none
of the phases' processes, writes no file, journals nothing, and renders
the report to stdout instead of `docs/`; the one thing that still runs
is the Sentinel's read-only baseline — the `~/.email-mcp` manifest plus
the launchctl label reads. Effects require a human to type the flag.

**The report** is `docs/rc-report-<date>.md`, appended to as the pass
goes so a crash keeps the evidence it earned. Each phase contributes a
section with its acceptance criterion as a checkbox — checked only on a
pass — and whatever evidence the phase recorded.

**The journal** is `~/.email-mcp-rc/rc-<timestamp>.json`, deliberately
outside the state root so the runner's own bookkeeping can never
register as drift in its own manifest (the runner refuses a
`--state-dir` inside it). It is flushed *before* each phase starts, so a
`kill -9` — which this RC performs on purpose — leaves a journal naming
the phase that was in flight. `--resume` re-runs that phase and skips
everything already settled.

**Manual steps** print what to do and take `pass` / `fail` / `skip`,
optionally followed by `: evidence`. With no operator attached the step
is recorded PENDING and the pass continues; a pending step keeps the
whole run INCOMPLETE. An unattended run never invents a human verdict.

Exit codes: `0` passed (or dry run) · `1` a phase failed or is unbound ·
`2` usage · `3` the Sentinel refused to start · `4` material sentinel
drift · `5` incomplete (manual steps outstanding).

## 5. What "passed" means

A complete run needs passing automated checks, a clean Sentinel report and
recorded operator evidence for manual phases P09, P14, P18 and P19. Keep
reports private. Use `--soak-report` to review repeated runs.

P15 checks the on-disk migration path with synthetic state. It needs no
repository history. It refuses to run if the obsolete dispatcher label is
active in the user’s launchd domain. This check does not exercise the
installer or writer from any historical release.
