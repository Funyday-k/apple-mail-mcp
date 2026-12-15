# Apple Mail MCP

**Search and summarize local Apple Mail with Python and Rust.** Read thousands of messages in batches, inspect attachment types, and check what changed since the last scan.

**3 calls in 1.51 seconds**, down from 114 calls in 29.80 seconds. In the v2.0.0 benchmark on an Apple Silicon Mac, we read metadata for 4,986 messages and retrieved both plain text and HTML for 195 of them. With a warm cache the same task took **1.18 seconds**. Times are medians of three runs. [Benchmark and limits](docs/benchmarks.md)

## Install on macOS

Open Mail and let it sync. Use a dedicated environment with Python 3.11–3.14. The example uses the Apple Silicon wheel for macOS 26 or later.

```sh
python3 -m venv "$HOME/.venvs/apple-mail-mcp"
source "$HOME/.venvs/apple-mail-mcp/bin/activate"
python -m pip install https://github.com/Funyday-k/apple-mail-mcp/releases/download/v3.0.0/apple_mailbox_mcp-3.0.0-cp311-abi3-macosx_26_0_arm64.whl
apple-mailbox-mcp --version
```

On Intel or earlier macOS, install stable Rust and Xcode Command Line Tools. Replace the wheel installation line above with this source build.

```sh
python -m pip install https://github.com/Funyday-k/apple-mail-mcp/releases/download/v3.0.0/apple_mailbox_mcp-3.0.0.tar.gz
```

**Upgrading to v3** — Change any client command using `email-mcp` or `apple-mail-mcp` to `apple-mailbox-mcp` in the new environment. Existing state under `~/.email-mcp` stays in place. The bulk server still runs with `python -m email_mcp.bulk_server`.

**Development branch.** For [reviewed batch moves](docs/reference.md#batch-moves), install this checkout with `python -m pip install .` in a separate environment with Rust and Xcode Command Line Tools. These tools require a write-enabled standard server. The v3.0.0 downloads above predate them.

## Connect your MCP client

Give the app launching the server Full Disk Access in **System Settings → Privacy & Security**, then restart it. Mail content returned to your MCP client is subject to that client's data policy.

For Codex, add these entries to `~/.codex/config.toml`. Replace `YOUR_NAME` with your macOS account name. If you already have a standard Apple Mail server, add only the bulk entry.

```toml
[mcp_servers.apple-mail]
command = "/Users/YOUR_NAME/.venvs/apple-mail-mcp/bin/apple-mailbox-mcp"
env = { EMAIL_MCP_READ_ONLY = "1" }

[mcp_servers.apple-mail-bulk]
command = "/Users/YOUR_NAME/.venvs/apple-mail-mcp/bin/python"
args = ["-m", "email_mcp.bulk_server"]
env = { APPLE_MAIL_BULK_CACHE = "/Users/YOUR_NAME/Library/Caches/apple-mail-bulk" }
```

Restart your client and try **“List my mailboxes, then summarize my inbox by sender using mailbox_overview.”**

The standard server supplies account IDs and folder names. The bulk server is always read-only and supports projected searches, batch reads, summaries and change tracking.

[Bulk tools](docs/bulk-reads.md) · [Standard tools and setup](docs/reference.md) · [Releases](https://github.com/Funyday-k/apple-mail-mcp/releases)

Forked from [Paris Moschovakos’s Apple Mail MCP](https://github.com/parasxos/apple-mail-mcp). [MIT license](LICENSE).
