"""The Azure OpenAI tool-calling loop that turns a prompt into MCP modeling calls."""

from __future__ import annotations

import json
from typing import Callable

from openai import APIError, AsyncAzureOpenAI

from .config import Settings
from .mcp_session import PowerBIMcpSession


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + " ..."


class ModelingAgent:
    def __init__(
        self,
        settings: Settings,
        mcp: PowerBIMcpSession,
        system_prompt: str,
        log: Callable[[str], None] = print,
        verbose: bool = False,
    ):
        self.settings = settings
        self.mcp = mcp
        self.log = log
        self.verbose = verbose
        self.client = AsyncAzureOpenAI(
            azure_endpoint=settings.azure_endpoint,
            api_key=settings.azure_api_key,
            api_version=settings.azure_api_version,
        )
        self.tools = mcp.openai_tools()
        self.allowed = mcp.llm_tool_names()
        self.messages: list[dict] = [{"role": "system", "content": system_prompt}]
        self.tool_calls_made = 0  # used to decide whether 'exit' needs a confirmation

    async def _complete(self):
        kwargs = dict(
            model=self.settings.azure_deployment,
            messages=self.messages,
            tools=self.tools,
            parallel_tool_calls=False,
        )
        if self.settings.temperature is not None:
            kwargs["temperature"] = self.settings.temperature
        return await self.client.chat.completions.create(**kwargs)

    async def _run_tool(self, name: str, raw_args: str) -> str:
        try:
            args = json.loads(raw_args or "{}")
        except json.JSONDecodeError as exc:
            return f"Error: the tool arguments were not valid JSON ({exc}). Send valid JSON."
        if name not in self.allowed:
            return f"Error: tool '{name}' is not available. Opening and saving are done by the app."
        text, failed = await self.mcp.call(name, args)
        self.tool_calls_made += 1
        self.log(f"     {'FAILED' if failed else 'ok'}: {_short(text, 2000 if self.verbose else 300)}")
        return text[: self.settings.max_tool_result_chars]

    async def send(self, user_text: str) -> str:
        """Process one user prompt and return the assistant's final answer."""
        start = len(self.messages)
        self.messages.append({"role": "user", "content": user_text})
        try:
            for _ in range(self.settings.max_tool_rounds):
                response = await self._complete()
                msg = response.choices[0].message
                entry: dict = {"role": "assistant", "content": msg.content}
                if msg.tool_calls:
                    entry["tool_calls"] = [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.function.name, "arguments": c.function.arguments},
                        }
                        for c in msg.tool_calls
                    ]
                self.messages.append(entry)

                if not msg.tool_calls:
                    return msg.content or "(no answer)"

                for call in msg.tool_calls:
                    self.log(f"  -> {call.function.name} {_short(call.function.arguments, 2000 if self.verbose else 200)}")
                    text = await self._run_tool(call.function.name, call.function.arguments)
                    self.messages.append({"role": "tool", "tool_call_id": call.id, "content": text})

            return (
                f"Stopped after {self.settings.max_tool_rounds} tool rounds. "
                "Some changes may already be applied; check the model or type 'exit' to discard."
            )
        except APIError as exc:
            # Drop the half-finished turn (a dangling tool call would break the next request),
            # but keep a note so the LLM knows changes may already be in the model.
            del self.messages[start:]
            self.messages.append({"role": "user", "content": user_text})
            self.messages.append({
                "role": "assistant",
                "content": f"(This request stopped with an Azure OpenAI error: {exc}. "
                           "Some changes may already be applied.)",
            })
            return f"Azure OpenAI error: {exc}"
