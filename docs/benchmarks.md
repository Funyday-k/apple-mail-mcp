# Apple Mail MCP benchmarks

## Bulk reads in v2.0.0

A local Apple Silicon Mac read 13 common fields for 4,986 messages and both the plain text and HTML for 195 of them. The same message IDs were used across implementations. Timing includes stdio transfer and MCP SDK parsing. The client compared fields and bodies in memory. All three rounds matched on this sample.

| Implementation | Calls | Fresh cache | Reused cache |
| --- | ---: | ---: | ---: |
| Upstream 1.8.5 | 114 | 29.80 s | — |
| Earlier Python bulk revision | 3 | 6.28 s | 1.90 s |
| Python + Rust | 3 | **1.51 s** | **1.18 s** |

Values are medians of three runs with Python 3.14.3, MCP SDK 2.3.0 and Rust 1.100.1. The original server used 10 search pages, 100 metadata batches and four body batches. The bulk server combined the index and metadata request and read two body batches. Its projection omits unused headers. For the warm run the server restarted with the same application cache. OS caches were left intact.

The timed portion excludes process startup, client comparison, model inference and additional benchmark probes. Results depend on hardware, message size and local attachment availability. The comparison covers locally available metadata and sampled bodies. Remote downloads and binary attachment contents were outside the test.

[Reproduce the test](bulk-reads.md#benchmark) with [the benchmark client](../tools/benchmark_bulk.py). The earlier bulk revision was [6d0579c](https://github.com/Funyday-k/apple-mail-mcp/commit/6d0579c26029f3c84a8793603971451784801403).

## Historical upstream measurements

The following results come from [the upstream project](https://github.com/parasxos/apple-mail-mcp). They concern different operations and test data.

## Addressing one message in a large mailbox

Script: [`tools/bench_addressing.py`](../tools/bench_addressing.py)

The operation: fetch one known message (sender, subject, date) out of the
largest mailbox in the store.

| Mechanism | What it does | Result |
|---|---|---|
| Envelope Index (this server) | `SELECT ... WHERE ROWID = ?` against Mail's own SQLite store, read-only | **< 0.1 ms** median (10 runs) |
| AppleScript whose-clause | `first message of mailbox M whose subject is S` via Mail.app | **7.2–9.9 s** (7 runs, three scan depths) |

The whose-clause time was measured at three target depths (10%, 50%, 90% into
the mailbox) and is essentially depth-independent on this Mail version —
about 9.3 s median wherever the message sits.

Measured 2026-08-26 on Apple Silicon (arm64), macOS 26.5.2, against a live
store of 298,980 messages; the haystack mailbox held 71,344 messages. The
whose-clause is the *primitive* that AppleScript-based tooling builds on; how
any particular tool composes it varies, and a cold Mail.app or a bigger
mailbox pushes the AppleScript side well past this.

Earlier in this project's history the same operation measured 85.6 s on a
comparable mailbox; Mail's scripting layer appears faster today. We quote the
current reproducible number, not the historical one.

## Caveats, stated plainly

- The index side reads Mail's store directly and requires Full Disk Access.
- AppleScript timings vary with Mail.app state (cold vs warm); the reported
  range covers 7 runs across two sessions.
- Search-speed claims ("milliseconds over hundreds of thousands of messages")
  are FTS5 queries against the local body index; build time for that index on
  first setup is minutes and is reported by `status`.
