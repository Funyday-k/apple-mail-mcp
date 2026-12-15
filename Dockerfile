# Introspection only. Live mail access requires macOS and Mail.app.
FROM rust:1-slim-bookworm AS rust
FROM python:3.12-slim-bookworm AS build
COPY --from=rust /usr/local/cargo /usr/local/cargo
COPY --from=rust /usr/local/rustup /usr/local/rustup
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo PATH=/usr/local/cargo/bin:$PATH
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev
WORKDIR /src
COPY pyproject.toml setup.cfg README.md LICENSE MANIFEST.in llms-install.md ./
COPY email_mcp/ email_mcp/
COPY rust/Cargo.toml rust/Cargo.lock rust/
COPY rust/src/ rust/src/
COPY docs/*.md docs/
COPY tools/*.py tools/
RUN python -m pip wheel --wheel-dir /wheels .

FROM python:3.12-slim-bookworm
RUN --mount=type=bind,from=build,source=/wheels,target=/wheels \
    python -m pip install --no-index --find-links=/wheels /wheels/apple_mailbox_mcp-*.whl
ENTRYPOINT ["apple-mailbox-mcp"]
