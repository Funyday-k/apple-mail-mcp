# Standard server protocol

## 1. Tools

The [standard server](reference.md#tool-reference) registers 25 tools on main. The published v3.0.0 server has 21.
With `EMAIL_MCP_READ_ONLY=1` it registers only the 11 read-side tools.
The [bulk server](bulk-reads.md) has four separate read-only tools.
Use `tools/list` to inspect the active session’s schemas.

### Batch moves

See [batch moves](reference.md#batch-moves) for the four write-session tools.
A report describes local observations. Check the per-state counts even when
`ok` is true. An operation can return `selection_changed` when a message is
unavailable, ambiguous, protected or no longer in the reviewed folder.
The server records `plan_create`, `plan_progress` for interrupted verification
and `plan_finish` on completion. An expired batch cannot issue new moves.

## 2. Envelope semantics

Every tool that returns an object speaks one envelope:

**Success** — `{ok: true, …tool-specific data}`.

**Failure** — `{ok: false, code, error, fix?, operation_id?}` where

- `code` — machine-readable snake_case string from the single namespace in
  §3. Stable: dispatch on it.
- `error` — one-line human/agent-readable prose, safe to surface verbatim.
  Never contains secrets, tracebacks, or message bodies.
- `fix` — optional concrete remedy: a command to run or a Settings pane to
  open (belt failures always say `fix: "run doctor"`).
- `operation_id` — **present on failure iff a durable artifact id had
  already been minted for the operation before it failed** (a plan id, a
  spool id). It is the same id the audit ledger's `op` field carries (§6),
  so a failed operation can be threaded to its ledger events in one lookup.
  It is never minted *for* a failure: a validation reject that touched
  nothing carries no `operation_id`.

Rules:

- **No exception escapes to the wire.** A traceback on the MCP transport is
  a contract violation, full stop (see §7).
- **Partial failure is data, not failure.** `failures[]` (triage_apply),
  `errors[]` (get_emails_batch) and `pending[]` (triage_apply) ride inside
  `ok: true` envelopes. `ok: false` means the *operation* did not happen.
- **Documented exceptions**: `doctor`'s top-level `ok` reports environment
  health (a failed check, not a failed tool call) — checks carrying
  `advisory: true` (an optional extra's permission, e.g. Accessibility)
  warn without gating it (additive key, 2026-08-04); `refresh_mail`'s
  `ok` reports the nudge outcome. Both are total functions and never
  crash.
- **Consumers must tolerate unknown keys** — the envelope grows additively
  (§8).
- **Mail access health:** MCP sessions add observed store health to both
  successful and failed tool responses. Degraded access does not change an
  independent operation's `ok` result. Host attribution is best effort, and
  restart guidance does not claim that a permission grant has been verified.

## 3. The error-code namespace

The code definitions live in `email_mcp/domain/codes.py`. Clients should
branch on the code, since the human-readable explanation may change.

### 3.1 Triage and mailbox codes

| Code | Raised by | Meaning |
|------|-----------|---------|
| `invalid_action` | triage_plan | missing/malformed/unknown action entry, bad flag color, move_to without mailbox |
| `destructive_action` | triage_plan | `delete` attempted through triage_plan — it has its own tool |
| `conflicting_actions` | triage_plan | duplicate or mutually exclusive actions in one plan |
| `unsupported_source` | triage_plan, mailbox_create, mailbox_delete | the email source lacks triage capabilities |
| `empty_selection` | triage_plan, triage_apply | no messages match, all vanished before planning, or exclusions leave no selected messages |
| `selection_too_large` | triage_plan, triage_plan_delete | selection over the cap (200 / 50, §5) — rejected, never truncated |
| `cross_account` | triage_plan (move_to), triage_plan_delete | selection spans accounts; add `account=` |
| `noop_move` | triage_plan | every selected message is already in the target mailbox |
| `unknown_mailbox` | triage_plan | move target not in the index and not in Mail.app |
| `invalid_name` | triage_plan, mailbox_create/delete | control character in a name — cannot be scripted |
| `plan_not_found` | triage_apply | no plan with that id |
| `plan_already_applied` | triage_apply | plan status is applied/failed — single-shot |
| `plan_expired` | triage_apply | TTL lapsed (600 s, §5) — re-run triage_plan |
| `plan_claimed` | triage_apply | another process holds the apply claim |
| `invalid_exclusion` | triage_apply | exclusions are malformed or contain IDs outside the reviewed plan; the draft stays usable |
| `osascript_unavailable` | triage_apply | osascript not found — macOS-only tool |
| `mail_unresponsive` | triage_apply, mailbox_create, mailbox_delete | Mail.app did not answer within the timeout |
| `automation_denied` | triage_apply, mailbox_create, mailbox_delete | Apple Events not authorised (osa −1743, §3.3) |
| `no_app` | triage_apply | Mail.app not reachable (osa −1728) |
| `script_error` | triage_apply, mailbox_create | batch/pre-flight script failed wholesale |
| `account_unresolvable` | triage_apply | plan's account id(s) not present in Mail.app |
| `unknown_account` | mailbox_create, mailbox_delete | account UUID not found |
| `not_empty` | mailbox_delete | mailbox holds messages — only empty ones are deletable |
| `accessibility_denied` | mailbox_delete (**literal-only**) | UI fallback blocked — Accessibility permission missing (osa −1719/−25211/−1743 in the System Events context) |
| `delete_failed` | mailbox_delete (**literal-only**) | mailbox survived both the delete verb and the UI path (phantom Exchange folder) |

`draft_unsupported` (additive 2026-08-02) — `create_draft` on an identity
without a declared drafts lane. Not a misconfiguration: the capability is
simply not declared/possible; the prose carries the enable steps.

### 3.2 Item-level codes (`failures[].code` inside triage_apply)

Per-message result vocabulary — data inside an `ok: true` envelope, never a
tool-level code:

| Code | Meaning |
|------|---------|
| `ok` | the batched script confirmed the action for this message (internal success marker; **never appears in `failures[]`**) |
| `mid_mismatch` | the Message-ID guard tripped — the ROWID points at a different message than planned; nothing was done to it |
| `applescript` | Mail returned an AppleScript error for this one message (detail carries the number + text) |
| `bulk_move` | Mail returned an error for a guarded local move batch and verification could not confirm this message moved; the batch may have partly succeeded, so inspect `verified` and `pending` before making a new plan |
| `no_result` | the script produced no line for this id |
| `batch_timeout` | osascript was killed at its chunk's deadline; verification (over a drain-sized window) may still confirm the message — the detail names the escape hatches (`EMAIL_MCP_TRIAGE_TIMEOUT`, `EMAIL_MCP_TRIAGE_DELETE_MAX`) |
| `not_attempted` | an earlier chunk stopped the batch, or another message failed the current local move chunk's identity guard; no action was issued for this message, so re-plan to retry |

Each `get_emails_batch` failure in `errors[]` includes `id`, `error` and `code`.

### 3.3 osascript numeric map

Numeric codes parsed from osascript stderr, and the namespace code each one
maps to (`OSA_CODE_MAP` in codes.py):

| osa code | Maps to | Context |
|----------|---------|---------|
| `-1743` | `automation_denied` | Apple Events not authorised. **Context-sensitive**: inside the mailbox_delete UI fallback (System Events), −1743 reads as `accessibility_denied` instead |
| `-1728` | `no_app` | Mail.app not installed / not reachable |
| `-1719` | `accessibility_denied` | System Events cannot reach Mail's UI |
| `-25211` | `accessibility_denied` | Accessibility explicitly disabled for the host process |
| `-10000` | `script_error` | "AppleEvent handler failed" — generic. **Advisory on mailbox delete**: Mail's delete verb often returns −10000 even when deletion succeeded, so there the outcome is decided by a live re-probe, never by this code |

`refresh_mail` exposes the raw `error_code` and the mapped string `code`.

### 3.4 Send codes

| Failure | Code |
|--------------------------|--------------|
| `header_injection: …` (compose-time CR/LF/NUL fence) | `header_injection` |
| `invalid_recipient: …` (control chars or unusable bare address in to/cc/bcc) | `invalid_recipient` |
| "Refusing to send as identity […]: recipient(s) not on its allowlist …" | `recipient_not_allowed` |
| "attachment not found: …" | `attachment_not_found` |
| "attachment is a directory: …" / "cannot read attachment …" | `attachment_unreadable` |
| "attachments total X MB, over the Y MB budget …" | `attachments_too_large` |
| "invalid header content: …" (stdlib refused a header value) | `invalid_header` |
| "\`to\` is required …" / "\`subject\` is required." / "\`body\` is empty." | `invalid_input` (shared belt code, §3.5) |
| "invalid send_at (want ISO-8601): …" | `invalid_send_at` |
| "send_at is in the past …" | `send_at_in_past` |
| "[i/d] transport unavailable: …" (preflight failed) | `transport_unavailable` |
| ssh_sendmail "ssh not found on PATH." / pipe "command not found: …" | `transport_unavailable` |
| ssh_sendmail "delivery pipe timed out …" / "delivery failed (exit N) …"; pipe "hung for 60s" / "delivery failed (exit N)"; smtp "SMTP delivery via host:port failed: …" | `delivery_failed` |
| smtp "SMTP auth failed for …" (wrong/expired app password) | `auth_failed` |
| SMTP secret source unavailable or unreadable | `credentials_unavailable` |
| transports "unknown transport driver …" / "bad transport params …"; smtp "needs a secret source"; pipe "\`command\` is empty."; every `IdentityError` about the identities file (malformed TOML, missing default, missing from_addr, duplicate from_addr, unknown driver/executor, graph table problems, no identity configured at all) | `identity_misconfigured` |
| `IdentityError` "unknown identity 'X'. Available: …" (bad `from_identity` argument) | `unknown_identity` |

These codes surface on `send_email`, `reply_email`, `schedule_email`, and —
because `IdentityError`/`GraphError` subclass `SendError` — inside
`cancel_scheduled`'s failure prose too.

### 3.5 Exception handling and dispatcher errors

The tool boundary converts exceptions into coded
envelopes (`BELT_CODES` in codes.py). Every belt logs the full traceback to
the log file and returns `fix: "run doctor"`:

| Code | Meaning |
|------|---------|
| `internal_error` | unexpected exception — the belt of last resort; the traceback is in the log |
| `not_found` | a referenced object does not exist (unknown message id, vanished attachment, unknown scheduled id) |
| `invalid_input` | a caller-supplied value could not be parsed/used (bad ISO datetime in `before`/`after`, malformed argument) |
| `mail_unavailable` | the Mail store is not readable — Mail not configured, or Full Disk Access missing |

Two spool codes are additive to the original belt namespace:

- **`spool_integrity`** is returned by `list_scheduled` when one or more
  scheduled-mail artifacts are corrupt, incomplete or unreadable. The result
  includes every healthy record plus an `integrity` report with raw counts,
  readable counts and named issues; it never converts damaged mail into an
  empty success.
- **`spool_eml_missing`** lives at the dispatcher/ledger level, not on a
  tool's wire. A claimed manifest whose frozen `.eml` is gone parks in
  `failed/`; the code appears on the `deliver` audit event.

## 4. Idempotency and retry — every mutating tool

The send dedupe key is the **Message-ID**: it is minted once at
compose/schedule time, frozen into the spool manifest and the Bcc-to-self
copy, and used by the Graph reconcile pass (`internetMessageId` lookups in
Drafts and Sent Items). After ANY ambiguous outcome, search for the
message_id before retrying — never blind-resend.

| Tool | Idempotent? | Retry rule |
|------|-------------|------------|
| `send_email` | **No** — every call composes a fresh Message-ID | `{ok: false}` before transport handoff (validation, allowlist, attachments, preflight) touched nothing: fix and retry freely. After an ambiguous transport outcome (timeout, crash): check for the returned/logged `message_id` (Bcc-to-self copy, audit `send` event) before resending |
| `reply_email` | **No** — same as send_email | same as send_email |
| `schedule_email` | **No per call** (fresh spool id + Message-ID each time). Atomic claim rename gives one concurrent owner, but a local delivery is **at-least-once** across the provider-handoff → `sent/` commit window: recovery may redeliver after a crash with an unknown outcome. Graph entries reconcile against Exchange and are never locally delivered while Exchange may still hold or have sent the draft | `{ok: false}` scheduled nothing — retry freely. `{ok: true}` means the frozen `.eml` and manifest were flushed and durably published; do NOT re-schedule, use `list_scheduled`/`cancel_scheduled`. Dedupe key: the manifest's frozen `message_id` |
| `cancel_scheduled` | **Effectively** — the pending→cancelled transition happens at most once (atomic rename fence); repeats and races return `{ok: false}` explaining the current state, mutating nothing | safe to retry until a terminal answer; graph revoke failures leave the entry pending with instructions (Exchange keeps the job until the revoke is CONFIRMED) |
| `triage_plan` | Each call freezes a NEW plan file (durable artifact, zero mail mutation) | retry freely; superseded plans expire on their own (TTL 600 s) and are GC'd (7 d) |
| `triage_plan_delete` | same as triage_plan | same |
| `triage_apply` | **Exactly-once per plan** — the atomic claim rename means one apply owns the plan; a re-invocation returns `plan_claimed` (mid-flight) or `plan_already_applied` (done), never re-mutates | do not re-invoke mid-flight (large plans run minutes); after `batch_timeout` the verify pass has already reconciled what landed — read `failures[]`/`pending[]`, don't re-apply; `not_attempted` leftovers need a fresh plan |
| `mailbox_create` | **Yes** — already-exists short-circuits to `{ok: true, existed: true}` without touching Mail | retry freely |
| `mailbox_delete` | **Yes** — already-absent returns `{ok: true, existed: false}`; outcome decided by live re-probe, not by AppleScript's (often false) error | retry freely |

Scheduled-delivery retry (dispatcher-side, not caller-visible): 5 attempts
per message with 2/5/15/45/120-minute backoff, then park in `failed/` with
`last_error` + a macOS notification. A dispatcher that dies mid-delivery is
recovered after 10 minutes (attempt consumed). If the provider had already
accepted the bytes, that recovery can deliver the same frozen Message-ID
again; callers must reconcile instead of assuming exactly-once delivery.

Spool create/update durability: write a unique temp file in the target
directory, set mode 0600, write fully, fsync the file, atomically replace the
canonical path, then fsync the directory. The manifest is published after the
frozen `.eml`, so it is the commit record. Scans count canonical files before
parsing and report invalid JSON, mismatched ids, broken `.json`/`.eml` pairs,
unexpected files and interrupted temp writes. Healthy siblings continue to
dispatch; doctor/status/list/purge never infer “nothing queued” from a parse
failure.

## 5. Caps and TTLs (live config defaults)

Caps REJECT, never truncate. Values below are the defaults from
`email_mcp/config.py`. Environment overrides are shown where available.

| Limit | Default | Knob |
|-------|---------|------|
| triage plan size | 200 messages | `EMAIL_MCP_TRIAGE_MAX` |
| delete plan size | 50 messages | `EMAIL_MCP_TRIAGE_DELETE_MAX` |
| plan TTL (draft → applicable) | 600 s | `EMAIL_MCP_TRIAGE_TTL` |
| plan GC horizon | 7 days | fixed |
| abandoned apply claim finalised as failed | 2 × TTL, only when no process holds its owner lock | fixed |
| apply chunk size | 10 messages per sub-script; a timeout kills one chunk and banks the rest | fixed (`_CHUNK_SIZE`) |
| apply script timeout (per chunk) | auto: max(60, 30 + 12·chunk) s — 12 s/msg is the worst per-message cost measured live (2026-08-01, 71k-message Exchange store) | `EMAIL_MCP_TRIAGE_TIMEOUT` (>0 overrides, per chunk) |
| apply/mailbox verify | 3 polls × 2.0 s; after a killed chunk, polls stretch to cover one chunk-budget of async drain | `EMAIL_MCP_TRIAGE_VERIFY_POLLS` / `…_VERIFY_INTERVAL` |
| batch read | 50 ids | fixed (`_BATCH_MAX_IDS`) |
| search / list / scheduled page | default 50, **max 500** | `limit` parameter (1..500; over-cap rejects `invalid_input` — added 2026-08-01 after an uncapped 20k-row page took the server down) |
| attachment budget per message | 20 MB pre-base64 | `EMAIL_MCP_MAX_ATTACH_MB` |
| body bytes served per message | 2 000 000 | `EMAIL_MCP_MAX_BODY_BYTES` |
| scheduled-send attempts | 5, backoff 2/5/15/45/120 min | `EMAIL_MCP_SEND_RETRIES` (backoff fixed) |
| dispatcher cadence | 60 s (launchd StartInterval) | fixed |
| stranded `sending/` recovery | 10 min | fixed |
| Graph reconcile grace after send_at | 10 min | fixed |
| schedule-in-the-past tolerance | 120 s | fixed |
| refresh_mail wait / timeout clamps | 0–60 s / 1–120 s | parameters, clamped |
| FTS (informational — derived state) | 2000 hits/search, 500 docs & 2.0 s inline pass, 512 KiB/doc | `EMAIL_MCP_FTS_*` |
| audit event size | 16 384 bytes | fixed (schema v1, §6) |
| audit subject field | 200 chars | fixed (schema v1) |

## 6. Audit event schema v1

The ledger indexes the truths already frozen elsewhere (plan files, spool
manifests, Message-IDs) — it does not create truth. Storage: append-only
monthly JSONL, `~/.email-mcp/audit/YYYY-MM.jsonl`, dir 0700, files 0600.
ONE event per mutation. Two writer processes exist (server + launchd
dispatcher); each emit is a single `os.write` on an
`O_RDWR|O_CREAT|O_APPEND` fd resolved per event (RDWR so the tail probe can `pread`; `O_APPEND` carries the atomicity), so lines never interleave
and month rollover has no race.

**Envelope (always present):**

| Field | Meaning |
|-------|---------|
| `v` | schema version — `1` |
| `ts` | UTC ISO-8601 timestamp of the emit |
| `op` | operation id. **The durable artifact's own id where one exists** (spool id for send-later, plan id for triage — which threads dispatcher and server events for free), else a fresh mint. Same value a failure envelope exposes as `operation_id` (§2) |
| `src` | emitting process: `server`, `dispatcher`, or `cli` |
| `event` | event name (table below) |
| `outcome` | terminal result of the mutation (e.g. `sent`, `retry`, `failed`, `applied`, `cancelled`, `created`) |

**Optional fields** (only non-null keys are serialized): `identity`,
`account`, `mailbox`, `message_id`, `spool_id`, `plan_id`, `draft_id`,
`to`, `cc`, `bcc`, `subject`, `summary`, `detail`, `tool` (the MCP tool
name; present on every server-layer event — audit finding F9).

**Events** (placement rule: emit in the process that decides the outcome,
at the point it becomes durable):

| Event | Emitted by | Notes |
|-------|-----------|-------|
| `send` | server tool layer | every terminal outcome of send_email |
| `reply` | server tool layer | detail carries `orig_id` + `reply_all` |
| `schedule` | server tool layer | detail: executor, send_at, draft_id, graph_fallback |
| `deliver` | dispatcher | sent / retry / failed — incl. the eml-missing code `spool_eml_missing` |
| `recover` | dispatcher | stranded `sending/` entry returned to pending |
| `graph_adopt` | dispatcher | orphan Exchange draft adopted (crash-window recovery) |
| `graph_flip` | dispatcher | entry flipped graph → launchd (detail: reason) |
| `graph_sent` | dispatcher | Exchange confirmed the deferred send |
| `graph_cancelled_external` | dispatcher | draft discarded outside the spool (OWA/Outlook) |
| `cancel` | server tool layer | cancelled / too_late_sent / failed … |
| `plan_create` | library (build_plan) | carries the plan summary |
| `plan_finish` | library (`plans.finish` — the one seam covering apply success, all failure sites, expiry AND gc's stale-claim finalisation) | applied / failed / expired; carries the original summary, `planned`, accepted `selected` and `excluded` where available, and compact failure/pending outcomes. This outlives plan GC. |
| `mailbox_create` | server tool layer | emitted only when actually created (idempotent no-op emits nothing) |
| `mailbox_delete` | server tool layer | emitted only when a deletion was actually issued |
| `draft` | server tool layer | additive 2026-08-02: create_draft's both terminals — records COMPOSITION, not transmission (detail: draft_id, account; recipients on the event so the ledger is never blind to what was composed) |

Not ledger-worthy by design: FTS activity (derived state, rebuildable) and
`_graph_leave` no-evidence passes (would spam one event per tick while
Exchange is unreachable).

**No-bodies guarantee.** Events NEVER contain message bodies — not in
`detail`, not anywhere. `subject` is truncated to 200 chars. Recipient
addresses and summaries are allowed; body text is not, ever.

**16 KB truncation order.** An event is capped at 16 384 bytes
(`MAX_EVENT_BYTES`). When over, fields are shed in this order:
per-message lists first (`failures`/`pending`/`excluded` collapse to counts), then
`detail` wholesale. The envelope fields and `summary` ALWAYS survive — a
truncated event still says what happened, to how many, with which outcome.

**Emit-failure policy: log-and-continue, absolute.** An unwritable ledger
(missing dir, permissions, full disk) NEVER blocks mail: `emit()` never
raises; it logs the problem and returns None. The mutation stands.

**The documented event-loss window.** The ledger records mutations after
they become durable. Two loss modes exist and are accepted, documented
behavior — the ledger is an index of truth, not a second source of it:

1. A process killed between the durable mutation and its emit loses that
   one event. The mutation itself is intact and remains discoverable in the
   primary artifacts (spool manifest, plan file, Sent copy).
2. While the audit dir is unwritable, events are dropped (per the policy
   above) and the drop is logged.

Consequently events are **at-most-once per mutation** (and exactly-once in
normal operation); consumers must treat absence of an event as "not
recorded", never as proof the mutation did not happen.

**Reading the ledger:** the `audit` tool
(filters: `since`/`until`/`tool`/`event`/`plan_id`/`operation_id`/`limit`)
returns `{ok: true, events (newest-first), files_scanned, skipped_lines}` —
torn or corrupt lines are skipped and counted, never fatal. CLI:
`apple-mailbox-mcp audit --tail/--since/…` (JSONL on stdout). `doctor`
gains an `audit` check (dir exists, perms, writability).

## 7. Wire safety

- **stdout of the server process is the MCP transport.** Library and server
  code never print; logging goes through `log.get_logger()` to the log
  file. (The audit CLI and dispatcher `main()` print by design — they are
  separate entry points whose stdout is not the MCP wire.)
- **No exception crosses the wire.** Every tool is total: any path that
  could raise is either handled with a specific code or caught by a belt
  that logs the full traceback and returns
  `{ok: false, code: "internal_error", error, fix: "run doctor"}`.
- Every tool return is JSON-serializable (dataclasses/datetimes converted
  at the boundary).
- **One result, two compatible representations.** Tool calls carry the same
  envelope as legacy JSON text and as MCP `structuredContent`; the two are
  byte-semantically identical. `{ok: false}` remains an application result
  with MCP `isError: false`.
- **The advertised surface is complete.** Every tool has a human title,
  parameter descriptions, safety annotations, bounded/enum input schemas,
  and a JSON output schema with its typed success shape plus the common
  failure envelope.
- **Secrets never appear in envelopes, logs, or audit events.** Secret
  *references* (a Keychain item name, an `op://` path) may be named in
  error prose — the secret *values* never leave the driver.
- Message bodies never appear in audit events (§6); error prose never
  embeds bodies.
- SendError/TriageError messages are caller-fixable by construction and
  safe to surface verbatim.

## 8. Schema compatibility

Keep existing fields and codes stable. Review changes to required keys,
field types and error semantics as interface changes. New optional fields,
tools and codes can be added without changing existing meanings.

The tests compare the current server against three reviewed snapshots in
`tests/snapshots/`. The input snapshot covers parameters, the output
snapshot covers Python return types, and the wire snapshot covers declared
MCP output schemas for both success and failure. Update affected snapshots
only after reviewing the intended interface change.
