"""Every tool this server exposes, named once and driven once.

Two things are checked here that nothing else in the suite could check, because
both are about the surface rather than the behaviour behind it.

The first is the wire name. A tool is a thin wrapper around one daemon method,
and the only thing holding the two together is a string literal. Rename the
method in the core, forget the wrapper, and nothing fails until somebody calls
that tool for real — the daemon answers "unknown method" to a person, not to a
test. The table below is a second copy of those strings written down on purpose:
duplication is what makes it a test and not a restatement.

The second is what the tool tells a host about itself. Reading a chat and
deleting it arrive at the client in the same listing, and the four MCP hints are
all a host has to tell them apart before it decides whether to ask the user
first. They are asserted against a source of truth that predates them by
months — the daemon's own WRITE_METHODS, the set it uses to decide what needs a
confirmation and what goes into the audit log. Two answers to "does this write",
kept honest against each other.
"""

from __future__ import annotations

import base64
import inspect
import json
import re
from typing import Any

import pytest

from tgagent import capabilities, daemon, mcp_server

# Written out rather than derived: see the docstring. `tg_resolve` calling
# `resolve_link` is the reason this is worth a line each.
WIRE = {
    "tg_account_use": "account_use",
    "tg_accounts": "accounts",
    "tg_actions": "actions",
    "tg_activity": "activity",
    "tg_admin_log": "admin_log",
    "tg_alert": "alert",
    "tg_archive": "archive",
    "tg_ask": "ask",
    "tg_block": "block",
    "tg_bot_edit": "bot_edit",
    "tg_bot_info": "bot_info",
    "tg_cache_clear": "cache_clear",
    "tg_capabilities": "capabilities",
    "tg_chat_edit": "chat_edit",
    "tg_chat_info": "chat_info",
    "tg_click": "click",
    "tg_common_chats": "common_chats",
    "tg_contact_edit": "contact_edit",
    "tg_contacts": "contacts",
    "tg_create_group": "create_group",
    "tg_delete": "delete",
    "tg_dialogs": "dialogs",
    "tg_download": "download",
    "tg_download_many": "download_many",
    "tg_draft": "draft",
    "tg_drafts": "drafts",
    "tg_edit": "edit",
    "tg_events": "events",
    "tg_export": "export",
    "tg_folder_edit": "folder_edit",
    "tg_folders": "folders",
    "tg_forward": "forward",
    "tg_history": "history",
    "tg_history_batch": "history_batch",
    "tg_index": "index",
    "tg_invite": "invite",
    "tg_invites": "invites",
    "tg_leave": "leave",
    "tg_limits": "limits",
    "tg_mark_read": "mark_read",
    "tg_media": "media",
    "tg_memory": "memory",
    "tg_mentions": "mentions",
    "tg_message": "message",
    "tg_moderate": "moderate",
    "tg_mute": "mute",
    "tg_notify": "notify",
    "tg_participants": "participants",
    "tg_pending": "pending",
    "tg_person": "person",
    "tg_pin": "pin",
    "tg_pin_message": "pin_message",
    "tg_poll": "poll",
    "tg_react": "react",
    "tg_remind": "remind",
    "tg_resolve": "resolve_link",
    "tg_rules": "rules",
    "tg_saved_tags": "saved_tags",
    "tg_schedule": "schedule",
    "tg_scheduled": "scheduled",
    "tg_search": "search",
    "tg_send": "send",
    "tg_send_file": "send_file",
    "tg_send_location": "send_location",
    "tg_send_sticker": "send_sticker",
    "tg_sessions": "sessions",
    "tg_status": "status",
    "tg_stickers": "stickers",
    "tg_stories": "stories",
    "tg_structure": "structure",
    "tg_summarize": "summarize",
    "tg_topic_create": "topic_create",
    "tg_topic_edit": "topic_edit",
    "tg_topics": "topics",
    "tg_transcribe": "transcribe",
    "tg_translate": "translate",
    "tg_unread": "unread",
    "tg_view": "view",
    "tg_wait": "wait",
}

# A real 1x1 PNG: tg_view returns an Image, and the MCP layer reads the file to
# put it on the wire, so a placeholder string would fail somewhere unhelpful.
ONE_PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmM"
    "IQAAAABJRU5ErkJggg=="
)

MARKER = "e2f4a1"


@pytest.fixture
def tools():
    return mcp_server.mcp._tool_manager._tools


@pytest.fixture
def wire(monkeypatch, tmp_path):
    """Stand in for the daemon, and remember what was asked of it."""
    png = tmp_path / "pixel.png"
    png.write_bytes(ONE_PIXEL)
    seen: dict[str, Any] = {}

    # Positional-only, exactly like the real one: tg_actions passes an argument
    # named `method`, and a keyword parameter here would swallow it.
    async def fake_call(method: str, /, **params: Any) -> Any:
        seen["method"] = method
        seen["params"] = params
        # One shape that satisfies every caller: `path` is what tg_view reads,
        # the marker is what the other seventy-eight hand back untouched.
        return {"marker": MARKER, "path": str(png)}

    monkeypatch.setattr(mcp_server, "call", fake_call)
    return seen


def sample(spec: dict[str, Any]) -> Any:
    """Something of the right type for a required argument.

    The value is never looked at — the daemon is a fake here — so the only thing
    that matters is that it survives validation.
    """
    kind = spec.get("type")
    if kind is None and spec.get("anyOf"):
        kind = next((b["type"] for b in spec["anyOf"] if b.get("type") != "null"), "string")
    return {
        "string": "me",
        "integer": 1,
        "number": 1,
        "boolean": False,
        "array": [1] if spec.get("items", {}).get("type") == "integer" else ["me"],
        "object": {},
    }.get(kind, "me")


def minimal_args(tool: Any) -> dict[str, Any]:
    props = tool.parameters.get("properties", {})
    return {name: sample(props[name]) for name in tool.parameters.get("required", [])}


def test_the_table_names_exactly_the_tools_that_exist(tools):
    """A new tool has to be added here, and a deleted one has to leave."""
    assert set(WIRE) == set(tools)


@pytest.mark.parametrize("name", sorted(WIRE))
async def test_a_tool_calls_the_daemon_method_it_is_named_for(name, tools, wire):
    """The whole path, once per tool: arguments validate, the call goes out under
    the expected method, and the answer comes back to the caller."""
    result = await mcp_server.mcp.call_tool(name, minimal_args(tools[name]))
    assert wire["method"] == WIRE[name]
    assert not result.is_error, result.content
    body = result.content[0]
    if name == "tg_view":
        assert body.type == "image" and body.data
    else:
        assert json.loads(body.text)["marker"] == MARKER


async def test_an_argument_may_be_called_method(tools, wire):
    """tg_actions filters the audit by method name, and that word is also this
    server's own — every call to it raised TypeError until `call` made its first
    parameter positional-only."""
    result = await mcp_server.mcp.call_tool("tg_actions", {"method": "send", "limit": 5})
    assert not result.is_error, result.content
    assert wire["method"] == "actions"
    assert wire["params"]["method"] == "send"


async def test_an_argument_may_be_called_title(tools, wire):
    """`title` is schema metadata everywhere except inside `properties`, where it
    is somebody's argument — and tg_topic_create's required one."""
    schema = tools["tg_topic_create"].parameters
    assert "title" in schema["properties"], "required but not described"
    assert set(schema["required"]) <= set(schema["properties"])
    result = await mcp_server.mcp.call_tool(
        "tg_topic_create", {"chat": "me", "title": "Weekly"}
    )
    assert not result.is_error, result.content
    assert wire["params"]["title"] == "Weekly"


def test_no_tool_requires_an_argument_it_does_not_describe(tools):
    """The general form of the bug above, across all seventy-nine."""
    broken = {}
    for name, t in tools.items():
        undescribed = set(t.parameters.get("required", [])) - set(
            t.parameters.get("properties", {})
        )
        if undescribed:
            broken[name] = sorted(undescribed)
    assert not broken


# ------------------------------------------------------------------ the hints


HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")


def test_every_tool_declares_all_four_hints(tools):
    """Not "no false hint" — no *missing* hint.

    A host that has to decide whether to warn cannot tell an absent hint from a
    false one, and directories that consume this listing reject a tool where any
    of the four is missing or is not a boolean.
    """
    for name, tool in sorted(tools.items()):
        assert tool.annotations is not None, f"{name} declares nothing"
        said = tool.annotations.model_dump(by_alias=True)
        for hint in HINTS:
            assert isinstance(said.get(hint), bool), f"{name} leaves {hint} unsaid"


def test_a_tool_the_daemon_treats_as_a_write_is_not_advertised_as_a_read(tools):
    """Checked against WRITE_METHODS: the set that already decides what needs
    confirming and what goes into the audit log.

    That set is the older answer to "does this change anything", and it is the
    one with consequences, so a hint disagreeing with it is the hint that is
    wrong.
    """
    lying = sorted(
        name
        for name, method in WIRE.items()
        if method in daemon.WRITE_METHODS and tools[name].annotations.read_only_hint
    )
    assert not lying, f"advertised read-only, audited as writes: {lying}"


def test_the_hints_agree_with_what_the_capabilities_report_calls_a_write(tools):
    """A third opinion, and the one the owner is shown.

    capabilities.py already sorts the tools by whether they need TG_ALLOW_WRITE;
    tg_capabilities answers "N of M available" out of it. Nothing may be
    read-only here and a write there.

    The other direction is allowed and listed by name: writing to this disk,
    switching the default account, or speaking through the agent's own bot are
    all changes that TG_ALLOW_WRITE has no opinion about, because none of them
    touches the owner's Telegram. Spelled out rather than counted, so that a new
    tool joining that set is a decision somebody makes on purpose.
    """
    writes = set(capabilities.WRITE_TOOLS) | set(capabilities.PARTIAL_WRITE_TOOLS)
    read_only = {n for n, t in tools.items() if t.annotations.read_only_hint}
    assert not (writes & read_only), "advertised read-only, needs write permission"
    assert (writes | read_only) | {
        "tg_account_use",     # the default account, on this disk
        "tg_cache_clear",     # a cached index, on this disk
        "tg_rules",           # the alert rules, on this disk
        "tg_download",        # files
        "tg_download_many",
        "tg_export",
        "tg_index",           # a local database of the correspondence
        "tg_memory",          # dossiers, written by an external model
        "tg_alert",           # all three speak through the agent's own bot,
        "tg_ask",             # never through the owner's account
        "tg_remind",
    } == set(tools)


def test_a_read_only_tool_is_not_also_called_destructive(tools):
    """The two together say "changes nothing, and may destroy something"."""
    both = sorted(
        name
        for name, tool in tools.items()
        if tool.annotations.read_only_hint and tool.annotations.destructive_hint
    )
    assert not both


def test_a_tool_cannot_be_registered_without_saying_what_it_does():
    """The table is not a default with an override; it is the gate.

    Silence about `destructive` is the one thing a host must never be handed, so
    a tool with no line in TOOL_HINTS fails at import rather than shipping a
    guess.
    """
    with pytest.raises(RuntimeError, match="TOOL_HINTS"):
        mcp_server.annotations_for("tg_something_new")


def test_the_hint_table_carries_no_line_for_a_tool_that_is_gone(tools):
    assert set(mcp_server.TOOL_HINTS) == set(tools)


async def test_the_hints_reach_the_listing():
    """Declared on the object is not the same as sent to the client.

    This asserts against the listing the client actually receives, so a change
    in how the library serialises annotations cannot pass unnoticed.
    """
    assert "annotations" in inspect.getsource(mcp_server.tool)
    listed = {t.name: t for t in await mcp_server.mcp.list_tools()}
    assert len(listed) == len(WIRE)
    sent = listed["tg_delete"].model_dump(by_alias=True, exclude_none=True)
    assert sent["annotations"] == {
        "readOnlyHint": False, "destructiveHint": True,
        "idempotentHint": True, "openWorldHint": True,
    }
    for name, tool in listed.items():
        got = tool.model_dump(by_alias=True, exclude_none=True).get("annotations", {})
        assert all(isinstance(got.get(h), bool) for h in HINTS), name


def test_no_tool_is_registered_outside_the_wrapper():
    """`@mcp.tool` would skip the gate above without changing how the call site
    reads — the one mistake this whole arrangement cannot survive."""
    src = (mcp_server.config.ROOT / "tgagent" / "mcp_server.py").read_text()
    assert not re.search(r"^@mcp\.tool\(", src, re.M)
