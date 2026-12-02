"""Start the Power BI Modeling MCP server and talk to it over stdio."""

from __future__ import annotations

import copy
import os
import shutil
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .config import Settings


class McpToolError(RuntimeError):
    """A tool call that had to succeed did not."""


def _attr(obj: Any, *names: str, default: Any = None) -> Any:
    """Read the first attribute that exists (mcp 1.x uses camelCase, 2.x snake_case)."""
    for name in names:
        value = getattr(obj, name, None)
        if value is not None:
            return value
    return default


def result_text(result: Any) -> str:
    parts = []
    for item in _attr(result, "content", default=[]) or []:
        text = getattr(item, "text", None)
        parts.append(text if text is not None else str(item))
    # The server returns no content at all for many successful writes.
    return "\n".join(parts) if parts else "Succeeded (the server returned no details)."


def result_failed(result: Any, text: str) -> bool:
    if _attr(result, "is_error", "isError", default=False):
        return True
    return '"success":false' in text.replace(" ", "").lower()


def inline_refs(schema: dict) -> dict:
    """Replace local "$ref" pointers with the schema they point to.

    Some tool schemas use refs like "#/properties/request/...", which OpenAI
    function definitions may reject. Recursive refs are cut off safely.
    """
    root = schema

    def resolve(pointer: str) -> Any:
        node: Any = root
        for part in pointer.lstrip("#/").split("/"):
            node = node[part.replace("~1", "/").replace("~0", "~")]
        return node

    def walk(node: Any, seen: tuple[str, ...]) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#"):
                if ref in seen:
                    return {"type": "object"}
                try:
                    target = resolve(ref)
                except (KeyError, IndexError, TypeError):
                    return {"type": "object"}
                merged = {**copy.deepcopy(target), **{k: v for k, v in node.items() if k != "$ref"}}
                return walk(merged, seen + (ref,))
            return {k: walk(v, seen) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v, seen) for v in node]
        return node

    return walk(schema, ())


class PowerBIMcpSession:
    """Async context manager: starts the server on enter, stops it on exit."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.session: ClientSession | None = None
        self.tools: list[Any] = []
        self._stack: AsyncExitStack | None = None

    async def __aenter__(self) -> "PowerBIMcpSession":
        self._stack = AsyncExitStack()
        try:
            await self._start()
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(self, *exc_info) -> None:
        if self._stack:
            await self._stack.aclose()

    async def _start(self) -> None:
        command = shutil.which(self.settings.mcp_command)
        if command is None:
            raise McpToolError(
                f"'{self.settings.mcp_command}' was not found. Install Node.js 18 or later "
                "(it includes npx) and open a new terminal."
            )
        self.settings.log_dir.mkdir(parents=True, exist_ok=True)
        # The server writes its own log lines to stderr; keep them out of the console.
        server_log = self._stack.enter_context(
            open(self.settings.log_dir / "mcp-server.log", "a", encoding="utf-8")
        )
        params = StdioServerParameters(
            command=command, args=self.settings.mcp_args, env=dict(os.environ)
        )
        read, write = await self._stack.enter_async_context(stdio_client(params, errlog=server_log))
        self.session = await self._stack.enter_async_context(ClientSession(read, write))
        await self.session.initialize()
        self.tools = (await self.session.list_tools()).tools

    # ----- low-level calls --------------------------------------------------

    def _schema(self, tool_name: str) -> dict:
        for tool in self.tools:
            if tool.name == tool_name:
                return _attr(tool, "input_schema", "inputSchema", default={}) or {}
        raise McpToolError(f"The MCP server has no tool named '{tool_name}'.")

    async def call(self, tool_name: str, arguments: dict) -> tuple[str, bool]:
        """Call any tool. Returns (text, failed). Never raises for tool errors."""
        assert self.session is not None
        try:
            result = await self.session.call_tool(tool_name, arguments)
        except Exception as exc:  # transport or validation problems
            return f"Error: {exc}", True
        text = result_text(result)
        return text, result_failed(result, text)

    async def call_operation(self, tool_name: str, request: dict) -> str:
        """Call an '<x>_operations' tool that must succeed; raise McpToolError if not."""
        props = self._schema(tool_name).get("properties") or {}
        arguments = {"request": request} if "request" in props else request
        text, failed = await self.call(tool_name, arguments)
        if failed:
            raise McpToolError(f"{request.get('operation')} failed: {text}")
        return text

    # ----- what the app needs -----------------------------------------------

    async def connect_folder(self, tmdl_folder: Path) -> str:
        return await self.call_operation(
            "connection_operations", {"operation": "ConnectFolder", "folderPath": str(tmdl_folder)}
        )

    async def export_to_folder(self, tmdl_folder: Path) -> str:
        return await self.call_operation(
            "database_operations",
            {"operation": "ExportToTmdlFolder", "tmdlFolderPath": str(tmdl_folder)},
        )

    def llm_tool_names(self) -> set[str]:
        return {t.name for t in self.tools if t.name not in self.settings.hidden_tools}

    def openai_tools(self) -> list[dict]:
        """Describe the MCP tools in the format Azure OpenAI expects."""
        allowed = self.llm_tool_names()
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description or "",
                    "parameters": inline_refs(
                        _attr(tool, "input_schema", "inputSchema", default=None)
                        or {"type": "object", "properties": {}}
                    ),
                },
            }
            for tool in self.tools
            if tool.name in allowed
        ]
