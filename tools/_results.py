"""Helpers for building app-tool results that the calling model can read.

When an app-tool returns a bare `PrefabApp`, FastMCP sends the model only a
fixed placeholder ("[Rendered Prefab UI]") as text content. That is fine on
success, but on failure the model cannot tell anything went wrong and may
describe a dashboard that never loaded. `ui_with_message` keeps the same
rendered UI for the user while giving the model a plain-text explanation.
"""

from __future__ import annotations

from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent
from prefab_ui import PrefabApp


def ui_with_message(app: PrefabApp, message: str) -> ToolResult:
    """Wrap a rendered app with a text message addressed to the model.

    Args:
        app: The Prefab app to render for the user (e.g. an error card).
        message: Plain-text explanation for the model, e.g. what failed
            and how to retry.

    Returns:
        A `ToolResult` whose structured content renders `app` and whose
        text content is `message`.
    """
    return ToolResult(
        content=[TextContent(type="text", text=message)],
        structured_content=app,
    )


def tool_failure_message(tool_name: str, reason: str) -> str:
    """Build the model-facing text for a failed app-tool call.

    Args:
        tool_name: Name of the tool that failed, e.g. "price_history".
        reason: The user-facing error message.

    Returns:
        A message stating that no data was rendered and why.
    """
    return (
        f"{tool_name} failed and no data was rendered. Reason: {reason} "
        "The user is seeing an error card, not a chart."
    )
