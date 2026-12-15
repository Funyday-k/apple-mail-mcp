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

[Run the same workload](bulk-reads.md#benchmark) with the [benchmark client](../tools/benchmark_bulk.py).
It compares the two servers in the same installation. The published numbers above
refer to the original measurements and can differ from a new run.

## Batch move checks on main

Run `python tools/benchmark_moves.py` from a development checkout with
the test dependencies installed. It creates synthetic indexes in temporary
directories and replaces the Apple event handler with a fixture. It checks
1, 10, 25, 50, 100, 200, 769 and 816 messages and reports script counts,
planning time and execution time. The timing excludes Mail and Exchange.

For 769 messages the current Exchange strategy plans four batches in one
call and executes 31 scripts in one apply. Each script moves messages
individually. A pilot using one grouped Exchange event showed duplicate
local records after synchronization. The grouped path is disabled for
Exchange. No production speedup is claimed from the synthetic timings.
