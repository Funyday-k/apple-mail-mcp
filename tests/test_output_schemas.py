"""Check return annotations and the standard server's advertised MCP schemas."""
from __future__ import annotations

import asyncio
import inspect
import json
import typing
from pathlib import Path

import pytest

from email_mcp import envelope, server
from tests._mcp_sdk import sdk_attr

SNAPSHOT = Path(__file__).parent / "snapshots" / "output_schemas.json"
WIRE = SNAPSHOT.with_name("wire_output_schemas.json")


def derived_schemas() -> dict:
    """{tool name: success shape} for the 21-tool surface, derived from
    the return annotations of server.tool_* (the boundary adds ok)."""
    shapes = {}
    for name in dir(server):
        if not name.startswith("tool_"):
            continue
        fn = inspect.unwrap(getattr(server, name))
        shape = envelope.schema_of(typing.get_type_hints(fn)["return"])
        if isinstance(shape, dict):
            shape = {"ok": "bool", **shape}
        shapes[name[len("tool_"):]] = shape
    return shapes


def _render(schemas: dict) -> str:
    """Canonical byte form: sorted keys, 2-space indent, trailing newline —
    regenerating an unchanged surface is a byte-identical file."""
    return json.dumps(schemas, indent=2, sort_keys=True) + "\n"


# --------------------------------------------------------------------- #
# The derived freeze                                                    #
# --------------------------------------------------------------------- #


def test_output_schemas_match_snapshot():
    current = derived_schemas()
    assert len(current) == 21
    if not SNAPSHOT.exists():
        # The freeze must be self-defending: a deleted snapshot fails
        # loudly instead of silently re-freezing whatever the types now
        # derive. Restore it from git, or regenerate DELIBERATELY:
        #   python -c "from tests.test_output_schemas import *; \
        #              SNAPSHOT.write_text(_render(derived_schemas()))"
        pytest.fail(
            "tests/snapshots/output_schemas.json is missing — the "
            "outputSchema freeze (contract §8) cannot be verified. Restore "
            "it via `git checkout tests/snapshots/` or regenerate "
            "deliberately."
        )
    frozen = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert current == frozen, (
        "outputSchema drift against tests/snapshots/output_schemas.json — "
        "tool outputs are covered by snapshot tests (docs/protocol.md §8). If the "
        "change is genuinely intended, regenerate the snapshot and say so "
        "explicitly in the change description."
    )


def test_snapshot_regeneration_is_byte_stable():
    first = _render(derived_schemas())
    second = _render(derived_schemas())
    assert first == second  # two derivations, identical bytes
    assert first == SNAPSHOT.read_text(encoding="utf-8")


def test_every_tool_declares_a_structured_output_schema(monkeypatch):
    """Modern clients get a declared envelope as well as legacy JSON text."""
    monkeypatch.delenv("EMAIL_MCP_READ_ONLY", raising=False)
    mcp = server._build_mcp_server()
    tools = asyncio.run(mcp.list_tools())
    assert len(tools) == 21
    schemas = {t.name: sdk_attr(t, "outputSchema", "output_schema")
               for t in tools}
    assert all(schema is not None for schema in schemas.values())
    assert all(schema.get("type") == "object" for schema in schemas.values())
    assert all(len(schema.get("anyOf", [])) == 2
               for schema in schemas.values())


def test_all_advertised_output_schemas_match_snapshot(monkeypatch):
    """Include every advertised success variant and failure envelope."""
    monkeypatch.delenv("EMAIL_MCP_READ_ONLY", raising=False)
    tools = asyncio.run(server._build_mcp_server().list_tools())
    schemas = {t.name: sdk_attr(t, "outputSchema", "output_schema") for t in tools}
    assert schemas.keys() == derived_schemas().keys()
    assert schemas == json.loads(WIRE.read_text(encoding="utf-8"))
