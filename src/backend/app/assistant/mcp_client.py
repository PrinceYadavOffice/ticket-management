"""MCP client side: connect to the ticket MCP server and call its tools.

One connection per chat turn. In production the server is a subprocess (stdio)
started for the current user. Tests pass an in-process server instead.
"""

from __future__ import annotations

import inspect
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from mcp import Client, StdioServerParameters

from app.core.config import settings

_BACKEND_DIR = Path(__file__).resolve().parents[2]

UNAVAILABLE = {
    "ok": False,
    "error": {
        "code": "TOOL_UNAVAILABLE",
        "message": "The ticket service is unavailable right now. Nothing was read or changed.",
        "details": {},
    },
}


def stdio_target(user_id: int) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.assistant.mcp_server"],
        env={**os.environ, "MCP_ACTING_USER_ID": str(user_id)},
        cwd=str(_BACKEND_DIR),
    )


class ToolSession:
    """Tools available during one chat turn."""

    def __init__(self, client: Client | None, specs: list[dict]) -> None:
        self._client = client
        self.specs = specs  # [{"name", "description", "parameters"}] as shown to the LLM
        self.available = client is not None

    async def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if self._client is None:
            return UNAVAILABLE
        try:
            result = await self._client.call_tool(
                name, args, read_timeout_seconds=settings.mcp_timeout_seconds
            )
        except Exception:
            return UNAVAILABLE
        data = result.structured_content
        if not isinstance(data, dict) or "ok" not in data:
            try:
                data = json.loads(result.content[0].text)
            except Exception:
                data = None
        if isinstance(data, dict) and "result" in data and "ok" not in data:
            data = data["result"]
        if not isinstance(data, dict) or "ok" not in data:
            if result.is_error:
                text = result.content[0].text if result.content else "Tool call failed"
                return {"ok": False, "error": {"code": "TOOL_ERROR", "message": text, "details": {}}}
            return UNAVAILABLE
        return data


class McpGateway:
    def __init__(self, target_for_user: Callable[[int], Any] = stdio_target) -> None:
        self._target_for_user = target_for_user

    @asynccontextmanager
    async def session(self, user_id: int) -> AsyncIterator[ToolSession]:
        """Yields a ToolSession. If the server cannot start, tools are marked unavailable."""
        try:
            client_cm = Client(self._target_for_user(user_id))
            client = await client_cm.__aenter__()
        except Exception:
            yield ToolSession(None, [])
            return
        try:
            try:
                listed = await client.list_tools()
                specs = [_to_llm_spec(t) for t in listed.tools]
            except Exception:
                yield ToolSession(None, [])
                return
            yield ToolSession(client, specs)
        finally:
            try:
                await client_cm.__aexit__(None, None, None)
            except Exception:
                pass


def _to_llm_spec(tool: Any) -> dict:
    """MCP tool schema -> LLM tool spec, with the `confirmed` flag hidden from the LLM."""
    schema = json.loads(json.dumps(tool.input_schema or {"type": "object", "properties": {}}))
    props = schema.get("properties", {})
    props.pop("confirmed", None)
    for prop in props.values():
        prop.pop("title", None)
    schema.pop("title", None)
    if "required" in schema:
        schema["required"] = [r for r in schema["required"] if r != "confirmed"]
    return {"name": tool.name, "description": inspect.cleandoc(tool.description or ""), "parameters": schema}
