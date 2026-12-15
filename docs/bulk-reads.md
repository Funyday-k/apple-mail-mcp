# Bulk reads for Apple Mail

The local Python + Rust MCP server adds four read tools alongside the usual Apple Mail server. The normal entry points, write permissions, plan limits, and mail database are unchanged. Both processes can run together. The companion has no mail mutation tools.

## Run from a checkout

Build from source with Python 3.11+, a current stable Rust toolchain (rustc, cargo), and the platform linker. macOS needs the Xcode command-line tools. The extension is built through setuptools-rust from the locked Cargo manifest. A matching prebuilt wheel needs no compiler at runtime. Use a separate virtual environment so the installed Apple Mail server is unaffected.

From the repository root:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
export APPLE_MAIL_BULK_CACHE="/absolute/path/outside/the/checkout/private-cache"
.venv/bin/python -m email_mcp.bulk_server
```

Replace the cache placeholder with a local, owner-only directory outside synced folders. The server creates it with mode 0700 if absent. For an MCP client use the absolute interpreter path, arguments `["-m", "email_mcp.bulk_server"]`, this checkout as the working directory, and the same cache environment variable. Use a distinct server name. There is no need to change the existing server configuration. The calling application must already be able to read the local Mail store. The companion does not refresh Mail or download missing messages.

## Execution model

The bulk server always imports the PyO3 extension. There is no backend option. Rebuild after editing Rust sources. An import failure means the native install must be repaired before serving requests.

* Python manages MCP, read-only SQLite snapshots, cache transactions, character and transfer decoding, HTML conversion and result budgets.
* Rust resolves Apple Mail shards, checks local attachments, traverses MIME boundaries and returns text parts, hashes file and index state and compares snapshots. Four shared Rayon workers perform file operations outside the GIL. Attachment payloads stay out of the Python interface.
* The scanner rejects symlinks in shard paths, non-regular messages and files over 64 MiB. Malformed multipart structure, more than 4,096 parts, nesting above 48 levels or unsupported text transfer encoding can yield unavailable results. Use coverage when interpreting counts.
* Native fingerprints use a new representation. Establish a fresh initial checkpoint when upgrading from the earlier Python implementation. An old checkpoint may report every row as modified once. Cache records are automatically rebuilt on a miss.

Run `cargo test --locked --manifest-path rust/Cargo.toml` for native tests and `python -m pytest -q tests/test_bulk.py` for the Python integration.

## Choosing a tool

Use the account UUID and exact decoded folder name returned by the original `list_mailboxes` tool. Folder names include their parent path. The account and folder scope is checked even on explicit message IDs.

| Tool | Usage |
| --- | --- |
| `mailbox_overview` | Counts of local messages, read state, flags, UTC months, senders and domains. Optional `attachment_details=true` adds MIME counts per message, image-only and reply counts, coverage and cache counters. |
| `search_emails_bulk` | Up to 10,000 rows per page. Filter by exact sender address, literal subject fragment and timezone-aware ISO timestamps. Lower bound inclusive, upper exclusive, using the index's sent timestamp when supported. SQLite case folding applies. |
| `get_emails_bulk` | An ordered list of up to 10,000 decimal IDs, deduplicated before paging. Page limits are 10,000 for index, 1,000 for metadata, 500 for preview and 100 for full. Missing or out-of-folder IDs return a missing_id marker. |
| `mailbox_changes` | Return added, modified and removed local IDs relative to an explicit checkpoint. Retrieve details only for relevant added or modified IDs. |

For a compact inventory, request only the needed fields. For example:

```json
{
  "account": "<account UUID>",
  "mailbox": "Inbox",
  "fields": ["id", "from_addr", "subject", "flagged", "has_attachment"],
  "limit": 500
}
```

Default search fields are id, subject, from_addr, date, unread, flagged, flag_color, has_attachment, thread_id and size. Optional index fields are to, cc and snippet. The recipients are joined in batches. No mail file is opened for these fields. For MIME information request attachment_count, attachment_types, is_reply or coverage. These fields use the local mail file on cache misses. The reply indicator checks the In-Reply-To and References headers. Full view includes body_text and body_html with the upstream body length limit. Preview truncates plain text at preview_chars. Neither view returns raw attachment bytes.

Search and explicit-ID reads return next_offset. Repeat the same arguments with that offset until it is null. A 6 MB projected JSON row budget can shorten pages. Allow for additional MCP framing, text and structured content. A single oversized row needs a smaller projection or preview. Prefer overview or small pages for clients with tighter output limits. Search ordering is newest first with local ID as a tiebreaker. Concurrent updates can shift offset pages. Reconcile IDs after long scans.

## Local coverage and recovery

* The index is opened with SQLite mode=ro and observes committed WAL data. A read transaction covers each index page, including recipients. Files are read separately. A detected concurrent file change returns unknown metadata and a changed coverage status.
* has_attachment is the index signal. MIME counts reflect locally available parts, including inline images that meet the upstream attachment definition. Partial files are checked against fetched parts. Missing or unreadable metadata is unknown. Treat partial, missing, changed and unavailable as incomplete for decisions that require the original document. An empty local folder can still have a positive advertised count.
* The initial changes call enumerates local IDs. Save the returned checkpoint **after** processing the page and any required follow-up reads successfully. On failure retry with the previous checkpoint. Handle duplicate deliveries idempotently. Never use a checkpoint from a different folder. Unknown or expired tokens fail explicitly. Rebuild from an initial call after cache loss or a long interruption.
* Every changes call compares the current local index, recipients, file signatures and partial attachment availability against the reference snapshot. It handles backdated arrivals and read/flag changes. Moves across folders appear as a removal and an addition. Removed means absent from this folder. Only membership changes and final state are visible between scans. This uses a linear local scan without MIME parsing. File changes are inferred from filesystem metadata. Content changes preserving all checked attributes can go undetected.
* The private SQLite file contains up to 100,000 metadata entries and eight recent distinct snapshots per folder. It stores opaque digests, local IDs, MIME types, counts and coverage. It stores no message text, subjects, sender addresses, raw headers or attachment names. Body requests read local files afresh. Protect this cache as private data. Cache updates are transactional and independent of the Mail database.

## Benchmark

Run the client in an environment with the same MCP SDK as the baseline. Use an absolute original executable and an explicit folder. Do not commit any live mailbox results.

```sh
.venv/bin/python tools/benchmark_bulk.py \
  --original /absolute/path/to/original/apple-mailbox-mcp \
  --account '<account UUID>' --mailbox Inbox \
  --subject 'Example digest|Example notification' --rounds 3
```

For a historical comparison, pass `--previous /path/to/trusted/checkout` to the **benchmark only**. It executes that checkout in its own process and cache. Alternate rounds reverse the order of the two bulk revisions. Only run checkouts you trust. A supervisor records each server process's lifetime user + system CPU time and peak resident memory via wait4, including initialization and any additional probes. These are process-level metrics, separate from the main timed workload.

Each round starts the baseline in read-only mode with disposable state. It then starts the companion with a fresh cache and restarts it with that same cache. The optional subject regex is matched against the entire trimmed subject. The baseline and companion use identical body IDs. The client compares the fields and bodies in memory and emits aggregate JSON lines. A mismatch stops the benchmark. Check for concurrent mailbox changes before interpreting a failure.

Compare the original index + metadata + body calls with the companion metadata + body calls. The latter metadata projection already contains the selected index fields. Index-only, overview and sync are separate probes. Timing sums elapsed MCP call times, including transport and SDK parsing, excluding process startup, initialization, tool listing and client comparison. Text bytes measure the UTF-8 text content only. Cold refers to the application cache. The benchmark does not flush operating system caches.

Run `python -m pytest -q tests/test_bulk.py` on the synthetic fixture for cache invalidation, interrupted work, partial mail, filtering, paging and folder isolation.
