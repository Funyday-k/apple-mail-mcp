# Apple Mail MCP · Standard server reference

Local-first MCP server for Apple Mail on macOS. It reads Mail's own envelope
database and `.emlx` files directly, maintains an optional full-body search
index, and can backfill bodies from your own Exchange or IMAP provider when
Mail has not downloaded them. Sending, drafts and scheduling use explicitly
configured identities; without an identity, every sending tool stays
unavailable while reading continues to work.

## Install

The only installed command is `apple-mailbox-mcp`. When upgrading a client
configuration, point its standard server command at this executable in your
virtual environment. Existing state under `~/.email-mcp` stays in place.
See the [protocol](protocol.md), [architecture](architecture.md) and [release checks](release-checks.md).

For the current fork, follow the [release installation steps](../README.md#install-on-macos). The commands below describe the standard server. The [bulk server](bulk-reads.md) runs alongside it and needs no sending identity. To upgrade this fork, install a new asset from [GitHub Releases](https://github.com/Funyday-k/apple-mail-mcp/releases).

For development, install stable Rust and the Xcode Command Line Tools, then run:

```bash
git clone https://github.com/Funyday-k/apple-mail-mcp.git
cd apple-mail-mcp
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
```

## Register with Claude Code

Add to `~/.claude.json` (merge with whatever is already there) — point at the venv's installed entry point:

```json
{
  "mcpServers": {
    "apple-mail": {
      "type": "stdio",
      "command": "/path/to/apple-mail-mcp/.venv/bin/apple-mailbox-mcp"
    }
  }
}
```

Restart Claude Code and run `/mcp`. `apple-mail` should appear with 25 tools on main (21 in v3.0.0)
across search, sending, scheduling, triage and diagnostics; the complete list
is in [Tool reference](#tool-reference). With `EMAIL_MCP_READ_ONLY=1`, only
the 11 non-mutating mail tools register.

## Command-line status and recovery

The normal operator view is intentionally human-readable:

```bash
apple-mailbox-mcp --help
apple-mailbox-mcp status
```

`status` groups mail access, sending, search, activity history and scheduled
delivery into one READY / NEEDS ATTENTION verdict. It shows queue counts, the
next readable scheduled message, and every failed message's id, recipients,
attempt count and last error. Its numbered next steps prefer automatic repair
when available and otherwise name the exact diagnostic or recovery command.
It remains available when the managed state configuration itself is refused.

For scripts, `apple-mailbox-mcp status --json` prints the same snapshot as JSON. For
the complete low-level diagnostic report use `apple-mailbox-mcp doctor`; safe managed
repairs are previewed and applied with `apple-mailbox-mcp doctor --fix`. Raw scheduled
record details remain available with `apple-mailbox-mcp dispatcher --status`.

For a cautious first run, restrict an environment-configured identity to its
own address by adding this flag to the server's `env` block:

```json
    "apple-mail": {
      "type": "stdio",
      "command": "/path/to/apple-mail-mcp/.venv/bin/apple-mailbox-mcp",
      "env": { "EMAIL_MCP_SEND_ALLOW_ALL": "0" }
    }
```

`~/.claude.json` is machine-local and untracked. The flag is a safety policy,
not a secret; SMTP credentials belong in Keychain or 1Password, never here.

## macOS Full-Disk-Access

`~/Library/Mail` is gated by macOS. At startup the MCP server attempts a
small read of the Envelope Index. Every tool response carries the observed
`health.mail_store` status. If the probe fails, responses also carry
`degraded: ["no-store-access"]`, including successful operations that do not
need the store. Store-dependent failures and subsequent calls recheck access.

The health report distinguishes access denial, a missing store, a busy
database and other read failures. It includes a host candidate and the
server executable, with `attribution: "unverified"`. These are clues for
finding the responsible app, not proof of its macOS permission identity.

For denied access, open **System Settings → Privacy & Security → Full Disk
Access**, enable the app that launches the server, then fully quit and
relaunch that app if access still fails. The report includes the Settings
link and, when a bundle is available, an `open -R` command. macOS provides
no supported query that lets this server distinguish an absent grant from
a grant that needs a restart, so the guidance states that uncertainty.

Small, bounded observations can persist in `health.json` when the managed
state root already exists and is private. Startup does not create a state
root just to record health. `history_available` tells whether persistence
worked; CLI `doctor` reads this history without changing it. History contains
host candidates, status and timestamps, never message content.

## macOS Automation for refresh and mailbox changes

`refresh_mail` nudges Mail.app to fetch new messages via AppleScript. This requires a second permission, separate from Full Disk Access:

System Settings → Privacy & Security → Automation → *your terminal app* → toggle **Mail** on.

The first call surfaces the macOS prompt; until granted, `refresh_mail` returns `ok: false` with `error_code: -1743` and a clear message pointing at Privacy & Security. The other read tools don't need this permission.

## Sending mail (`send_email` / `reply_email`)

Two write tools compose the outgoing message (plain + minimal HTML) and
deliver it. They deliberately do **not** go through Mail.app: its AppleScript
compose path wraps the body in a collapsed `Apple-Mail-URLShareWrapperClass`
blockquote that renders as an *empty* message in Outlook/Exchange (reproduced
across six compose variants — it's the OS, not the script). Delivery runs over
the sending identity's transport — out of the box, an existing SSH session to
a CERN host (see [Identities & transports](#identities--transports) for SMTP
and pipe lanes). A `Bcc`-to-self is added automatically so there's a
searchable record (delivery leaves no Exchange *Sent* copy).

**Opt-in safety guard.** Sending is unrestricted by default (since
2026-08-01); the client's per-send permission prompt is the everyday
checkpoint. An identity that *declares* a restriction — an `allowlist`, or
`allow_all = false` (env identity: `EMAIL_MCP_SEND_ALLOWLIST`, or
`EMAIL_MCP_SEND_ALLOW_ALL=0`) — is restricted to that allowlist plus its
own address, so a trial mistake can only reach you. A blocked send returns
`{ok: false, error}` naming the address; it never leaves the machine.

**Partial refusal.** An SMTP server may take some envelope recipients and
refuse others in the same session (a `550` on a dead address, say). The
receipt always carries the envelope truth: `accepted` (addresses the server
took) and `refused` (address → the server's own line, e.g.
`"550 5.1.1 no such user"`). When any *intended* recipient was refused the
receipt is `{ok: false, code: "partial_delivery", error, message_id,
accepted, refused, ...}` — the `message_id` did go out to `accepted`, so
resend to the refused addresses only. The automatic Bcc-to-self copy is a
record, not a delivery: a server refusing only that copy leaves the send
`ok: true` with the refusal listed. The ledger records the same verdict
(`send`/`reply` outcome `partial`), never `sent`. The `ssh_sendmail` and
`pipe` lanes hand the envelope to an MTA, which turns refusals into bounces
instead, so `refused` is always empty there.

**Attachments.** Pass `attachments` as a list of local file paths. Each file
is attached with a MIME type guessed from its name (fallback
`application/octet-stream`); the plain+HTML body pair is wrapped in
`multipart/mixed`, exactly what normal clients emit. Directories are refused
(zip first). The total is capped at `EMAIL_MCP_MAX_ATTACH_MB` (default 20 MB
of file bytes — base64 adds ~33% on the wire) and an over-budget call fails
before anything is sent.

**SSH prerequisite.** A live SSH `ControlMaster` socket to the send host.
Establish it yourself (any SSH login with
`-o ControlMaster=yes -o ControlPath=~/.ssh/email-mcp-sock -o ControlPersist=4h`)
and the tools reuse it. Optionally point `EMAIL_MCP_SSH_BOOTSTRAP` (or the
identity's `bootstrap` param) at a script that re-establishes a cold socket
headlessly — the repo's `tools/lxplus_mail_master.sh` is a documented,
CERN-flavoured example (sources a secrets file, generates a TOTP). With no
bootstrap configured (the default), a cold socket is reported as a clear
transport error instead of being repaired.

End-to-end send test (real delivery — use one of your own addresses first):

```bash
apple-mailbox-mcp --send-test you@example.org
```

Prints `{ok, message_id, to, cc, bcc, ...}`. A non-self address is refused
only when the selected identity declares an allowlist or
`allow_all = false`.

## Identities & transports

Outgoing mail is routed by **identity**: the From: address
decides the transport. `~/.email-mcp/identities.toml` (override:
`EMAIL_MCP_IDENTITIES`) maps identity names to a From address, a transport
driver, and that driver's parameters; `send_email` / `reply_email` /
`schedule_email` take an optional `from_identity` to pick one (omit for the
file's `default`). Each identity can declare its **own allowlist**. When that
guard is enabled, the identity's own address is always allowed; identities
also keep separate Bcc-to-self targets, provider capabilities and Message-ID
domains.

**No file needed for one identity:** with `identities.toml` absent, a single
identity named `default` is synthesized from the environment. The minimal
trio for the ssh lane is `EMAIL_MCP_FROM_ADDR`, `EMAIL_MCP_SEND_HOST` and
`EMAIL_MCP_SEND_USER` — set those three and sending works with no TOML file.
The defaults are empty: with neither a file nor
`EMAIL_MCP_FROM_ADDR`, the send tools fail with a clear
`no sending identity configured` error naming both remedies. Reading needs
no sending configuration at all.

Three drivers ship, all stdlib:

| Driver | What it is |
|---|---|
| `ssh_sendmail` | the original production path: `sendmail` over an SSH `ControlMaster` session |
| `smtp` | `smtplib`, STARTTLS (or implicit TLS on port 465); password read from macOS Keychain or 1Password |
| `pipe` | pipe the raw message to a local command (`/usr/sbin/sendmail -t -i`, msmtp, …) |

Picking between the first two: corporate submission hosts are often
published only in the intranet's DNS (`smtp.cern.ch` is — it does not
resolve from home, VPN off). If your org's SMTP host is intranet-only and
you work off-site, `ssh_sendmail` through a login host you can always
reach is the sturdier lane; the smtp driver reports an unresolvable host
as a DNS failure, verbatim, so the two cases are easy to tell apart.

**Trust store.** Both TLS lanes (`smtp`, Graph) verify the peer — certificate
required, hostname checked — through one rule (`email_mcp/tls.py`): a bundle
you set in `SSL_CERT_FILE` / `SSL_CERT_DIR` is honoured as is; otherwise the
interpreter's own store when it exists; otherwise `certifi`'s bundle (a direct
dependency), which is what python.org framework builds need — they ship no
root-CA bundle, and a bare `ssl.create_default_context()` holds zero anchors,
so every handshake fails with `CERTIFICATE_VERIFY_FAILED` on every retry. The
smtp driver's preflight (`ensure`) performs the verified handshake without
AUTH, so a broken store surfaces as `transport_unavailable` with the OpenSSL
verdict and the store that judged it, before any password or message is
spoken; `doctor` prints the same under `trust_store` per identity.

A complete `~/.email-mcp/identities.toml` (chmod 600). The known keys
(`from_addr`, `from_name`, `driver`, `allowlist`, `allow_all`, `bcc_self`)
configure the identity; every other key in a block is a parameter for its
driver:

```toml
default = "work"

[work]                                  # ssh_sendmail — sendmail on a remote host
from_addr = "you@example.org"
from_name = "Your Name"
driver    = "ssh_sendmail"
host      = "mailhost.example.org"
user      = "yourlogin"
socket    = "~/.ssh/email-mcp-sock"
# bootstrap = "~/bin/my-ssh-bootstrap.sh"  # optional headless socket re-establisher
# delivery_cmd = "/usr/sbin/sendmail"   # remote delivery command (default)

[gmail]                                 # smtp — app password in the Keychain
from_addr = "you@gmail.com"
from_name = "Your Name"
driver    = "smtp"
host      = "smtp.gmail.com"
port      = 587                         # 465 = implicit TLS, else STARTTLS
op        = "op://Personal/email-mcp gmail app password/password"  # 1Password secret ref
# keychain = "email-mcp-gmail"           # …or a macOS Keychain item; `op` wins if both
# username = "you@gmail.com"            # SMTP AUTH login (default: from_addr)

[local]                                 # pipe — whatever MTA you already run
from_addr = "you@example.com"
driver    = "pipe"
command   = "/usr/sbin/sendmail -t -i"
```

Store an SMTP password (for Gmail: an app password, which requires 2FA on
the Google account) in the Keychain once — `-s` must match the identity's
`keychain` value, `-a` its SMTP username:

```bash
security add-generic-password -s email-mcp-gmail -a you@gmail.com -w 'your-app-password'
```

Check every configured lane in one shot (part of the full diagnostic run):

```bash
apple-mailbox-mcp doctor
```

The `transports` check reports `{default, identities: {name: {ok, ...,
from_addr}}}` — an independent healthcheck per identity, so one broken
lane can't hide the others (`ok: false` on the ssh lane usually just means
a cold socket). `--transport-check` survives as a deprecated alias that
prints exactly that one check. To exercise a specific lane end-to-end:

```bash
apple-mailbox-mcp --send-test you@gmail.com --from-identity gmail
```

## Smoke test

```bash
apple-mailbox-mcp --selftest
```

Prints a small JSON summary (number of mailboxes, newest subject/from/date). If this works, the MCP server will work.

To exercise `refresh_mail` end-to-end against the live Mail.app:

```bash
apple-mailbox-mcp --refresh-test --refresh-wait 5
```

Prints `{ok, applescript_duration_ms, before, after, new_messages, ...}`. Exit code is non-zero on failure (permission denied, Mail.app missing, timeout).

## Run the test suite

```bash
cd apple-mail-mcp
pytest
```

The tests build a fake `~/Library/Mail/V10` tree in `tmp_path` — they don't read your real mail.

## Environment variables (all optional)

| Var | Default | Effect |
|---|---|---|
| `EMAIL_MCP_MAIL_DIR` | newest `~/Library/Mail/V*` | Override Mail.app base directory. |
| `EMAIL_MCP_SOURCE` | `apple` | Source adapter to load. Apple Mail is the built-in source. |
| `EMAIL_MCP_READ_ONLY` | `0` | `1` registers only the 11 non-mutating mail tools. Local search indexing and requested attachment materialisation can still write local files. |
| `EMAIL_MCP_STATE_DIR` | `~/.email-mcp` | One managed private root for scheduled mail, plans, Graph tokens, the body index and audit data. |
| `EMAIL_MCP_MAX_BODY_BYTES` | `2000000` | Cap on body returned per `get_email`. |
| `EMAIL_MCP_ATTACH_DIR` | `$TMPDIR/email-mcp` | Where `get_attachment` writes blobs. |
| `EMAIL_MCP_FROM_ADDR` | *(empty)* | From: address for outgoing mail. Required for env-only sending (with `identities.toml` absent). |
| `EMAIL_MCP_FROM_NAME` | *(empty)* | From: display name. |
| `EMAIL_MCP_SEND_ALLOW_ALL` | `1` | `0` engages the env identity's guard (allowlist + own address only). Setting `EMAIL_MCP_SEND_ALLOWLIST` engages it too. |
| `EMAIL_MCP_SEND_ALLOWLIST` | (From: addr) | Comma-separated addresses sending may reach while the guard is on; declaring this variable enables the guard. |
| `EMAIL_MCP_BCC_SELF` | `1` | Bcc the From: address on every send for a record. |
| `EMAIL_MCP_MAX_ATTACH_MB` | `20` | Total attachment budget per outgoing message (file bytes, pre-base64). |
| `EMAIL_MCP_SEND_RETRIES` | `5` | Delivery attempts per scheduled message before parking in `failed/`. |
| `EMAIL_MCP_TRIAGE_MAX` | `200` | Message cap per triage plan (bigger selections rejected). |
| `EMAIL_MCP_TRIAGE_DELETE_MAX` | `50` | Tighter cap per delete plan (`triage_plan_delete`). |
| `EMAIL_MCP_TRIAGE_TTL` | `600` | Seconds a draft plan stays applicable. |
| `EMAIL_MCP_TRIAGE_TIMEOUT` | `0` (auto) | Batch AppleScript timeout; 0 = 30 + 0.6×N s, clamped 60–300. |
| `EMAIL_MCP_TRIAGE_VERIFY_POLLS` / `_INTERVAL` | `3` / `2.0` | Verification polling against the index. |
| `EMAIL_MCP_SEND_HOST` | *(empty)* | SSH host used for delivery (env-only ssh lane). |
| `EMAIL_MCP_SEND_USER` | *(empty)* | SSH user on that host. |
| `EMAIL_MCP_SSH_SOCKET` | `~/.ssh/email-mcp-sock` | ControlMaster socket path. |
| `EMAIL_MCP_DELIVERY_CMD` | `/usr/sbin/sendmail` | Remote delivery command. |
| `EMAIL_MCP_SSH_BOOTSTRAP` | *(empty)* | Optional command that re-establishes a cold socket headlessly (`tools/lxplus_mail_master.sh` is a documented example). |
| `EMAIL_MCP_IDENTITIES` | `~/.email-mcp/identities.toml` | Identity routing file (see [Identities & transports](#identities--transports)); absent → one identity synthesized from the env vars above (needs `EMAIL_MCP_FROM_ADDR`). |
| `EMAIL_MCP_FTS_ENABLED` | `1` | `0` disables FTS body hits in `search_emails` (snippet-only search). |
| `EMAIL_MCP_FTS_MAX_HITS` | `2000` | Cap on FTS rowid hits folded into one search (newest kept). |
| `EMAIL_MCP_FTS_INLINE_BATCH` | `500` | Max documents the inline (search-time) incremental pass indexes. |
| `EMAIL_MCP_FTS_INLINE_BUDGET` | `2.0` | Wall-clock budget (s) for the inline incremental pass. |
| `EMAIL_MCP_FTS_DOC_CAP` | `524288` | Per-document cap (bytes) on extracted body text handed to the index. |
| `EMAIL_MCP_FTS_RECONCILE_DAYS` | `7` | How often `--sync` folds in a full rowid-set reconciliation. |
| `EMAIL_MCP_LOG_FILE` | `~/Library/Logs/email-mcp.log` | Debug log path; `off` disables file logging. |
| `EMAIL_MCP_LOG_LEVEL` | `INFO` | Log verbosity. |

The old per-component overrides (`EMAIL_MCP_SPOOL_DIR`,
`EMAIL_MCP_PLANS_DIR`, `EMAIL_MCP_GRAPH_DIR`, `EMAIL_MCP_FTS_DIR` and
`EMAIL_MCP_AUDIT_DIR`) are retired. If one is still set, apple-mailbox-mcp refuses
the state configuration and tells you to replace it with
`EMAIL_MCP_STATE_DIR`; it never silently writes to two state trees.

## Tool reference

All tools return JSON-friendly objects. apple-mailbox-mcp never opens Mail's own
database writable: mailbox changes go through Mail.app. “Read-only mode” is
about mail mutation, not absolute filesystem purity—`search_emails` may
incrementally maintain the private FTS index, `get_attachment` materialises a
requested file, and `refresh_mail` asks Mail.app to sync. Provider-backed body
backfill, drafts and server-side scheduling contact only the configured mail
provider.

MCP clients also receive a human title, help for every parameter, and safety
hints saying whether a tool is read-only, destructive, repeat-safe, or reaches
Mail.app/a provider. Existing bounds and choices—such as the 500-result page
cap, the three email views, and scheduled states—are published as JSON Schema
instead of living only in error messages.

Every call carries the same envelope twice: JSON text for existing clients and
`structuredContent` for clients that can consume typed results. Both contain
the identical `{ok: true, ...}` or `{ok: false, code, error, ...}` object;
application failures remain normal envelopes rather than protocol crashes.
The server requires MCP SDK 2.2.0 or newer in the 2.x line. It negotiates older
MCP wire revisions too, so existing stdio registrations do not need to change.

| Tool | Purpose |
|---|---|
| `search_emails(query, from_addr?, to_addr?, mailbox?, account?, before?, after?, has_attachment?, unread_only?, limit?, offset?)` | Full-text search over subject + sender + snippet, plus AND filters. |
| `get_email(id)` | Full headers, plain-text and HTML body, attachment list for one message. |
| `get_emails_batch(ids, view?)` | Full or metadata views for several message ids in one bounded call, with per-item errors. |
| `get_thread(thread_id)` | All messages in the conversation, oldest first. |
| `list_mailboxes()` | Every mailbox across every account, with counts. |
| `list_recent(mailbox?, account?, limit?)` | Newest messages first. |
| `get_attachment(id, attachment_id)` | Materialises the attachment to a tmp file; returns the path. The file is written under a generated local name inside `EMAIL_MCP_ATTACH_DIR`; `name` carries the sender's filename as metadata only. An attached message (`message/rfc822`) is listed as one attachment and materialises as `.eml`. |
| `refresh_mail(wait_seconds=5, timeout_seconds=30)` | Asks Mail.app to fetch new mail, waits, returns before/after snapshot + delta count. Launches Mail.app if it isn't running. Needs Automation permission (see above). |
| `send_email(to, subject, body, cc?, bcc?, attachments?, from_identity?)` | Compose and send. Comma-separated address strings. `attachments` = list of local file paths (each entry ONE path), attached with guessed MIME types; total capped at `EMAIL_MCP_MAX_ATTACH_MB` (default 20). `from_identity` picks the sending identity (see [Identities & transports](#identities--transports)). Auto Bcc-to-self. A declared allowlist applies per identity. Returns `{ok, message_id, to, cc, bcc, subject, attachments, accepted, refused}` or `{ok: false, code, error}` — `code: "partial_delivery"` when the server refused an intended recipient after taking the rest (see [Sending mail](#sending-mail-send_email--reply_email)). |
| `reply_email(id, body, reply_all?, cc?, bcc?, include_history?, attachments?, from_identity?)` | Reply with correct `In-Reply-To` / `References`, optional reply-all, quoted history and attachments. |
| `create_draft(to, subject, body, cc?, in_reply_to?, from_identity?)` | Create and verify a draft in a Graph-enabled identity's real Exchange Drafts folder; never sends it. |
| `schedule_email(to, subject, body, send_at, cc?, bcc?, attachments?, from_identity?, in_reply_to?, references?)` | Compose and durably freeze now. Pass the original's RFC `Message-ID` header (from `get_email`'s `message_id_header`, not its local `id`) as `in_reply_to`, and the original's `References` chain as `references`; the composer appends the parent id itself. Long Message-IDs are folded, never RFC 2047 encoded. Exchange identities can schedule server-side; other identities use the local background dispatcher. Returns `{ok, id, send_at, message_id, ...}`. |
| `list_scheduled(state?, limit?)` | The "Send Later mailbox": pending / sending / sent / failed / cancelled. If an on-disk record is corrupt or incomplete, returns healthy records plus `{ok: false, code: "spool_integrity", integrity: ...}` instead of a false empty list. |
| `cancel_scheduled(id)` | Cancel a pending scheduled message (sent/mid-flight cannot be recalled). While another process is arming the record (`schedule_email` in flight) or reconciling it (the dispatcher), the call is refused with `{ok: false, code: "spool_busy"}` and must be repeated; it never reports `cancelled` while a deferred draft may still be armed. If the Exchange revoke fails, the refusal carries `graph_draft_id` so you can discard the draft in Outlook/OWA. |
| `mailbox_batch_plan` | Freeze a filtered archive or move selection and preview the first page. |
| `mailbox_batch_apply` | Apply one reviewed selection or resume unattempted work. |
| `mailbox_batch_status` | Inspect the plan and compare current locations and flags. |
| `mailbox_batch_restore` | Prepare a separate, reviewable reverse move. |
| `triage_plan(filters..., actions)` | Stage a mailbox operation: same filters as `search_emails` + a list of dispositions. Mutates nothing; returns `{plan_id, count, summary, messages}` for review. |
| `triage_plan_delete(filters...)` | Stage a Trash move through the separate destructive door and tighter 50-message cap; still mutates nothing until apply. |
| `triage_apply(plan_id, exclude_ids?)` | Apply the retained messages from a reviewed plan and verify their state. Excluded envelope IDs remain untouched. Per-message failures are data. |
| `mailbox_create(account, path)` | Create a (nested) mailbox; idempotent. |
| `mailbox_delete(account, path)` | Delete an EMPTY LEAF mailbox; idempotent. Refuses `not_empty` (holds messages) and `not_leaf` (holds child mailboxes — Mail would delete the subtree). Outcome decided by live re-probe (Mail's delete verb lies); a probe Mail does not answer is `mail_unresponsive`, never absence (`mail_verified: false` when it happens after the verb). Escalates to UI scripting when the verb verifiably has no effect (needs Accessibility permission). |
| `doctor()` | Full installation, permission, transport, queue and index diagnostics with concrete fixes. |
| `audit(filters...)` | Query the local best-effort activity ledger; skipped torn/corrupt lines are counted explicitly. |

## Drafts (`create_draft`)

`create_draft` saves the message to the selected identity’s Exchange Drafts
folder. You can edit and send it from Mail, Outlook or your phone. The tool
cannot send the draft or fall back to another account. It uses the same MIME
composer as `send_email` because Mail’s scripted compose path can save a
draft to the wrong account ([archived security review, §2.12](https://github.com/Funyday-k/apple-mail-mcp/blob/v2.0.0/docs/security-posture.md#212-closed-by-lane-rejection--applescript-draft-save-is-silent-cross-account-egress)).

Drafts are a **declared, per-identity capability**: `drafts = "graph"`
plus a `[name.graph]` block (Microsoft/Exchange mailboxes — CERN, o365,
outlook.com work accounts). `apple-mailbox-mcp setup` enables it with one plain
question and one browser sign-in; the sign-in is bound to the identity's
own address and refused otherwise. Identities without a lane get
`{ok: false, code: "draft_unsupported"}` carrying the enable steps — the
tool never files into a different account instead.

Success is verified against Exchange, three legs or failure: the message
is a draft, it is OUR message (`internetMessageId` matches), and it sits
in the Drafts folder. `draft_id` is the server-side id; find the local
copy by subject or Message-ID once Mail syncs. Drafts support threading through
`in_reply_to` and do not support attachments.

## Scheduled send (`schedule_email` / `list_scheduled` / `cancel_scheduled`)

The MCP's "Send Later" — same semantics as Mail.app's native feature (which
has no automation API; verified against Mail.sdef), without touching Mail's
database:

- `schedule_email(..., send_at)` composes and **freezes** the full RFC-822
  now — recipients validated, any declared allowlist enforced, attachments
  embedded, threading headers (`in_reply_to`, `references`) set,
  Bcc-to-self added — into `~/.email-mcp/spool/pending/` (mode 0700).
  Naive `send_at` means local time; explicit offsets respected.
- Manifest creates and updates use a same-directory temporary file, flush the
  file, atomically replace the live record, and flush the directory. An
  interrupted update therefore leaves the previous valid manifest intact.
  `list_scheduled`, `apple-mailbox-mcp dispatcher --status`, and `apple-mailbox-mcp doctor`
  report corrupt JSON, missing `.eml`/manifest pairs and interrupted temp
  files; healthy siblings are still listed and dispatched.
- For local transports, a **launchd agent**
  (`com.email-mcp.dispatcher`, every 60 s +
  RunAtLoad) delivers what is due over the same SSH path, bootstrapping the
  ControlMaster if cold. Worst-case delivery lag is ~two ticks (~2 min) past
  `send_at` — measured 81 s in fleet testing. Mac asleep at send time → the
  message goes out on the first pass after wake, like Mail.app's "send when
  opened". A Graph-enabled Exchange identity hands the schedule to Exchange,
  so it can fire while the Mac is offline.
- Failures retry with backoff (2/5/15/45/120 min, `EMAIL_MCP_SEND_RETRIES`
  attempts, default 5), then park in `failed/` with the error + a macOS
  notification. `apple-mailbox-mcp status` lists each parked message and its actual
  error. Fix the reported cause, reschedule it from the MCP client, and keep
  the failed record until the replacement is confirmed. A dispatcher pass
  holds an exclusive lock on the spool (`spool/locks/`) for recovery,
  reconcile and dispatch together: an overlapping pass is refused with
  `skipped: "another dispatcher holds the spool"` instead of interleaving.
  Each record has its own lock as well, held by `schedule_email`,
  `cancel_scheduled` and the reconcile probe for their whole
  read-and-rewrite, so none of them acts on a record another has moved.
  Each claim stamps its own lease (`claimed_at` on the record); a claim in
  `sending/` counts as stranded only 10 minutes after that stamp, never
  because `send_at` is old.
- A **partial refusal** (the server took some recipients and refused
  others — see [Sending mail](#sending-mail-send_email--reply_email)) parks
  the record in `failed/` at once, never through the retry funnel: the
  accepted recipients already hold the message and a whole resend would
  duplicate it. The manifest keeps `code: "partial_delivery"`, `accepted`,
  `refused` and the `message_id` that went out; the ledger line is
  `deliver`/`partial`. Reschedule to the refused addresses only.
- Local scheduled delivery is **at-least-once across the transport handoff**.
  If the process dies after the provider accepts the message but before the
  record moves from `sending/` to `sent/`, recovery cannot know the outcome
  and may deliver it again 10 minutes after the claim. The frozen
  `Message-ID` is the deduplication key. Graph schedules reconcile against
  Exchange Drafts/Sent.
- Authorization happens at **schedule time** (inside the MCP server, where
  your config lives); the dispatcher deliberately does not re-check — it
  runs under launchd's bare environment where identity policy is not loaded.
- `apple-mailbox-mcp setup` installs the background sender and ends with a readiness
  or guided-recovery handoff. Use `apple-mailbox-mcp status` for the normal overview.
  Its direct operational commands are `apple-mailbox-mcp dispatcher --status`,
  `apple-mailbox-mcp dispatcher --install-launchd` and
  `apple-mailbox-mcp dispatcher --uninstall-launchd`; the log is at
  `~/.email-mcp/dispatcher.log`. Both agents carry the `EMAIL_MCP_*`
  settings in force when they were installed (paths made absolute), so a
  custom state root is the root the worker reads; change a setting and
  `apple-mailbox-mcp doctor --fix` re-renders them.
  Install and uninstall also boot out and
  remove the obsolete dispatcher agent (`com.paris.email-mcp-dispatcher`), so
  upgrading never leaves two dispatchers ticking over the same spool.

## Batch moves

These four tools are available on the development branch in write-enabled
standard sessions. The bulk server has no write access. A plan and an apply
are separate calls. Here is an example input for `mailbox_batch_plan`.

```json
{
  "account": "ACCOUNT_UUID",
  "mailbox": "Inbox",
  "action": "archive",
  "sender_exact": "jobs@example.org",
  "subject_prefix": "Job ",
  "subject_contains": ["Completed"],
  "subject_excludes": ["Warning"],
  "older_than_days": 30,
  "has_attachment": false
}
```

Use the exact folder path from `list_mailboxes`. Archive resolution requires
one recognized folder in that account (for example Archive, 存档 or 封存).
For other names use `action="move_to"` and an explicit `destination` in the
same account. For deletion use the existing capped `triage_plan_delete`.

- Supply message `ids`, an exact sender address, a subject prefix or a list
  of required terms. Terms match literally without regard to case. All
  required terms must match. Any excluded term disqualifies a message.
- Read, unflagged messages are the default. Use `unread` and `flagged`
  independently. Each takes false, true or null (either). An explicit ID
  list must be unique and every ID must satisfy the guards. Missing or
  ambiguous message identities invalidate the selection.
- `after` is inclusive and `before` exclusive. Use ISO timestamps with
  timezone offsets. Age is measured in full 24-hour periods.
- Up to 2,000 messages per plan. Each logical batch respects the lower of
  200 and `EMAIL_MCP_TRIAGE_MAX`. The initial preview shows 20 messages.
  Use `mailbox_batch_status(plan_id, offset, limit)` for additional pages
  (up to 200). Check the destination and count before applying.
- `mailbox_batch_apply(plan_id)` journals the IDs before each script and
  rechecks identities, folders, read flags, active flag colors and attachment
  indicators. Exchange uses individual moves in scripts of at most 25.
  Local folders support grouped moves up to 50. Other accounts use tens.
  Allow sufficient client timeout for large selections.
- Exchange can drop a redundant display name such as `"a@example.org" <a@example.org>`
  when reindexing a moved message. Destination and restore checks accept the
  bare address in either direction, including ASCII case differences. The
  source check before a move still requires the exact original sender.
- When a moved Exchange message temporarily loses its attachment indicator,
  apply polls the local index without repeating the move. With polling enabled,
  the extra wait is capped at 45 seconds across the whole apply. It checks for
  three consecutive matches after a gap and during the final attachment check.
  A clean batch with attachments normally adds two seconds at the end.
  Affected messages stay `pending` with an optional `attachment_pending: true`
  hint in the message entry. Recheck with `mailbox_batch_status`
  after synchronization. The indicator describes the index, not file integrity.
- After a disconnect, call `mailbox_batch_status` first. A live owner
  blocks concurrent apply. Use `resume=true` on apply for unattempted
  messages in an unexpired plan. A pending or duplicate identity stops
  resumption. Refresh, inspect and prepare a new selection if necessary.
  The default plan lifetime is ten minutes. Plan records are retained
  for up to seven days before lazy cleanup.
- For a later check use `mailbox_batch_status(plan_id, refresh=true)`.
  `refresh_ok` describes Mail's fetch request. A local verification is
  not proof of remote server persistence. Check `verified == count` and
  zero `pending`, `changed`, `duplicates` and `remaining`. Late changes to
  a completed selection produce `drift`. Duplicate identities are never
  deleted automatically.
- `mailbox_batch_restore(plan_id)` requires a completed, unchanged move
  and produces a new reverse plan. Review and apply that new ID to move
  the messages back. It never deletes messages or reverses other actions.

Empty folder deletion checks the account, selected folder, message count,
child count and confirmation text before confirming the Mail UI fallback.
It recognizes English, Simplified Chinese and Traditional Chinese menus.
Unknown dialogs and ambiguous paths require manual attention.

## Triage (`triage_plan` / `triage_apply` / `mailbox_create` / `mailbox_delete`)

`triage_plan` uses the same SQLite filters as `search_emails` and saves a
plan for review without changing any messages. After review, `triage_apply`
addresses each message by its Envelope Index ROWID, applies the changes in
batches through Mail and checks the results against the index.

- Dispositions: `move_to` (same-account; target must exist), `mark_read`,
  `mark_unread`, `flag` (color 0-6), `unflag`, `delete` (Mail's own delete
  verb → that account's Trash; nothing is erased permanently). Use `mailbox_batch_plan` for automatic
  archive resolution, or `move_to` with an explicit archive mailbox.
- **Plan/apply is two calls by design** — review the returned plan before
  applying. Plans live in `~/.email-mcp/plans/` (0700), expire after 10 min,
  cap at 200 messages (larger selections are rejected, never truncated).
  An atomic claim prevents concurrent applies. The active process holds
  an owner lock, so housekeeping cannot expire an apply still running.
- Pass `exclude_ids` to leave particular messages from the reviewed plan
  untouched. Unknown IDs and an all-excluded selection are refused before
  Mail runs, leaving the draft usable. The original plan and expiry stay
  fixed. A valid apply consumes the whole plan once; processing excluded
  messages later requires a new plan.
- Apply receipts retain `planned` as the original count and add `selected`
  and `excluded`. The accepted selection is saved before Mail runs and
  retained in the plan result and best-effort audit detail, including failures.
- Before mutating, each message's RFC Message-ID is re-checked against the
  plan — a message that moved or a recycled database id fails safe.
- Failures are per-message data (`failures[]`), not call errors; `pending[]`
  means the local index hasn't confirmed within the poll window (normal for
  Exchange — it syncs).
- ⚠ `mailbox_create` on **Exchange (EWS)** accounts: AppleScript-created
  folders may not persist server-side (observed live: Exchange silently
  reverted every move into one). Create Exchange folders in Mail.app/OWA;
  `mailbox_create` is reliable for local and plain-IMAP accounts.
- Requires Mail.app Automation permission (same as `refresh_mail`). The
  Envelope Index itself is **never opened writable** — all mutations go
  through Mail.app, which owns server sync.

## Body search coverage and recovery

Search responses, `apple-mailbox-mcp fts --status --json`, and `doctor` expose the
same coverage guidance. Counts cover all accounts, even when a particular
search is filtered. `coverage.state` is `incomplete` when known body gaps or
uncrawled rows remain, `unknown` when backlog cannot be checked, and
`no_known_gaps` when neither is observed. The last state does not prove an
exhaustive search: document size and result limits still apply.

`hits` counts the body matches for the query text before any filter, newest
first, up to `EMAIL_MCP_FTS_MAX_HITS`. Every one of them is accounted for,
once: `hits_returned` are in this page's results, `hits_other_pages` pass
every filter but sit on another page, and `hits_dropped` maps the reason for
each of the rest to a count. A reason is the search filter that excludes the
match, cheapest check first (`after`, `before`, `unread_only`, `mailbox`,
`account`, `from_addr`, `has_attachment`, `to_addr`), or `deleted` (marked
deleted in Mail), `not_in_mail` (moved or deleted after its body was
indexed, until reconciliation removes the record), `incomplete_row` (Mail's
row lacks its subject or mailbox record) or `unclassified` (the accounting
query failed and the server log says why). A match is never dropped for its
body: results carry the envelope fields Mail holds. Any drop, and an empty
page whose matches sit on other pages, sets `note`, so an empty `results`
list with `hits` above zero always says why.

`partial` documents may contain searchable text, but some body content may be
absent. `missing` and extraction errors require different recovery steps
from an uncrawled backlog. `docs.local_retry_exhausted` exposes documents
that reached the local retry limit. `remedies` distinguishes local sync,
local rebuild after restoring files, provider backfill, missing provider
configuration or identifiers, and provider errors. Graph and IMAP recovery
use explicitly configured identities. Reporting itself contacts no provider.

An unresolved mailbox lookup during retry preserves the existing document
and cached body. Reconciliation takes the index writer lock before reading
the Envelope Index, repairs ledger holes below the crawl high-water mark,
and removes a record only after two complete absence observations at least
24 hours apart. Reappearance clears the pending removal. Rebuild preserves
cached bodies and pending absence evidence where fresh local data cannot
replace them. `cleanup` exposes pending removals and cumulative removals,
repaired ledger holes, reappearances and deferred retries.

## Extension points

- **More sources**: implement `EmailSource` in `email_mcp/sources/`, register in `email_mcp/sources/__init__.py::_REGISTRY`, select via `EMAIL_MCP_SOURCE`.
- **Body indexing** is already built in: `apple-mailbox-mcp fts --build` indexes
  local `.emlx` bodies, and `search_emails` folds those hits in
  transparently.
- Additional providers and write capabilities should extend the source,
  transport and identity seams rather than bypassing the state and audit
  boundaries.

## Safety notes

- Opens the Envelope Index with `?mode=ro` (WAL-safe) — safe to run while Mail.app is active.
- Never writes to `~/Library/Mail`. Sending never touches the Mail store.
- Triage mutations go through Mail.app's AppleScript interface; the Envelope Index is never opened writable.
- `get_attachment` writes only to the configurable `EMAIL_MCP_ATTACH_DIR`.
- Returned bodies are capped by `EMAIL_MCP_MAX_BODY_BYTES`; outgoing
  attachments have the separate `EMAIL_MCP_MAX_ATTACH_MB` budget.
- Outward provider access is limited to configured delivery plus optional
  Exchange/IMAP body backfill, Graph drafts and server-side scheduling.
- SMTP secrets stay in Keychain/1Password. Graph access and refresh tokens
  are stored locally in 0600 files below the managed 0700 state root.
- The audit ledger is best-effort by design: an unwritable ledger never
  blocks a mail operation. Reconcile using the scheduled record, frozen
  Message-ID, Bcc-to-self copy or provider Sent Items.
