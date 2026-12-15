# Apple Mail MCP installation for agents

Use the [fork installation guide](README.md#install-on-macos) and the assets from [v2.0.0](https://github.com/Funyday-k/apple-mail-mcp/releases/tag/v2.0.0). The upstream PyPI distribution has the same package name. Use a separate environment and an explicit release URL.

1. Confirm macOS, Mail setup, Python 3.11–3.14 and the wheel platform. Source builds require a recent stable Rust toolchain and Xcode Command Line Tools.
2. Check the downloaded asset against SHA256SUMS. Run the environment's `apple-mailbox-mcp --version` and verify `2.0.0`. Test the native import with `python -c "from email_mcp import _mail_native"`.
3. Follow the [stdio example](README.md#connect-your-mcp-client). Keep existing servers and permissions intact. The host app needs user-granted Mail access. Keep the bulk cache in a private local directory.
4. Verify `list_mailboxes` on the standard server and `mailbox_overview` on the bulk server. Use the exact account UUID and folder name. See [coverage and checkpoints](docs/bulk-reads.md#local-coverage-and-recovery).

Use `apple-mailbox-mcp setup` to configure local state. The `update` command migrates state. To upgrade the software, install an explicit fork release or build the current checkout with `python -m pip install .`.
