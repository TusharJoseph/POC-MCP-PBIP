"""Tests for command parsing, schema handling and the LLM loop (no network needed)."""

import asyncio
import json
from types import SimpleNamespace

from pbip_editor.app import parse_command
from pbip_editor.config import load_settings
from pbip_editor.llm_agent import ModelingAgent
from pbip_editor.mcp_session import inline_refs, result_failed, result_text


def test_parse_command():
    assert parse_command("  SAVE ") == ("save", "")
    assert parse_command("exit") == ("exit", "")
    assert parse_command("quit") == ("exit", "")
    assert parse_command("help") == ("help", "")
    assert parse_command('"""') == ("multiline", "")
    assert parse_command('file "C:\\p\\prompt.txt"') == ("file", "C:\\p\\prompt.txt")
    assert parse_command("") == ("empty", "")
    # Words that only start with a command are normal prompts.
    assert parse_command("save the measure in Sales")[0] == "prompt"
    assert parse_command("exiting rows filter")[0] == "prompt"
    assert parse_command("filesize column")[0] == "prompt"


def test_inline_refs_resolves_pointers():
    schema = {
        "type": "object",
        "properties": {
            "a": {"type": "object", "properties": {"x": {"type": "string"}}},
            "b": {"$ref": "#/properties/a", "description": "copy"},
            "loop": {"$ref": "#/properties/loop"},
        },
    }
    out = inline_refs(schema)
    assert out["properties"]["b"] == {"type": "object", "properties": {"x": {"type": "string"}}, "description": "copy"}
    assert "$ref" not in json.dumps(out)


def test_result_helpers():
    ok = SimpleNamespace(content=[], is_error=False)
    assert "Succeeded" in result_text(ok)
    assert not result_failed(ok, result_text(ok))
    bad = SimpleNamespace(content=[SimpleNamespace(text='{"success": false}')], is_error=False)
    assert result_failed(bad, result_text(bad))
    camel = SimpleNamespace(content=[SimpleNamespace(text="x")], isError=True)
    assert result_failed(camel, "x")


# ----- LLM loop with a fake Azure OpenAI client and a fake MCP session -------

def _tool_call(call_id, name, args):
    return SimpleNamespace(id=call_id, function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def _reply(content=None, tool_calls=None):
    msg = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


class FakeCompletions:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    async def create(self, **kwargs):
        self.requests.append(json.loads(json.dumps(kwargs["messages"])))
        return self.replies.pop(0)


class FakeMcp:
    def __init__(self):
        self.calls = []

    def openai_tools(self):
        return [{"type": "function", "function": {"name": "measure_operations", "parameters": {"type": "object"}}}]

    def llm_tool_names(self):
        return {"measure_operations"}

    async def call(self, name, args):
        self.calls.append((name, args))
        return "Succeeded (the server returned no details).", False


def _agent(monkeypatch, replies):
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com/")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "test")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "test")
    settings = load_settings(env_file=None)
    mcp = FakeMcp()
    agent = ModelingAgent(settings, mcp, "system", log=lambda _: None)
    fake = FakeCompletions(replies)
    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
    return agent, mcp, fake


def test_agent_runs_tools_then_answers(monkeypatch):
    request = {"request": {"operation": "Create", "definitions": [{"tableName": "Sales", "name": "M", "expression": "1"}]}}
    agent, mcp, fake = _agent(monkeypatch, [
        _reply(tool_calls=[_tool_call("c1", "measure_operations", request)]),
        _reply(content="Created measure M."),
    ])
    answer = asyncio.run(agent.send("add measure M"))

    assert answer == "Created measure M."
    assert mcp.calls == [("measure_operations", request)]
    assert agent.tool_calls_made == 1
    second_request = fake.requests[1]
    assert second_request[-1]["role"] == "tool" and second_request[-1]["tool_call_id"] == "c1"


def test_agent_refuses_hidden_tools(monkeypatch):
    agent, mcp, fake = _agent(monkeypatch, [
        _reply(tool_calls=[_tool_call("c1", "database_operations", {"request": {"operation": "ExportToTmdlFolder"}})]),
        _reply(content="ok"),
    ])
    asyncio.run(agent.send("save it"))
    assert mcp.calls == []
    assert "not available" in fake.requests[1][-1]["content"]


def test_agent_stops_after_max_rounds(monkeypatch):
    monkeypatch.setenv("MAX_TOOL_ROUNDS", "2")
    call = _reply(tool_calls=[_tool_call("c", "measure_operations", {})])
    agent, mcp, _ = _agent(monkeypatch, [call, call])
    assert "Stopped after 2" in asyncio.run(agent.send("loop"))
    assert len(mcp.calls) == 2
