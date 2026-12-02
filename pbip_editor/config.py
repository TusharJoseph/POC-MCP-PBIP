"""Application settings, read from environment variables or a local .env file."""

from __future__ import annotations

import os
import shlex
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_MCP_PACKAGE = "@microsoft/powerbi-modeling-mcp@latest"
# --skipconfirmation approves every write without asking. That is safe here because
# the app backs up the model first and only writes to disk when you type "save".
DEFAULT_MCP_SERVER_ARGS = "--start --accept-eula --skipconfirmation"
# Opening and saving are done by the app itself, so the LLM never sees these tools.
DEFAULT_HIDDEN_TOOLS = "connection_operations,database_operations"


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _split_args(value: str) -> list[str]:
    """Split a command line. Keeps Windows backslashes intact."""
    if not value:
        return []
    if os.name == "nt":
        return [part.strip('"') for part in shlex.split(value, posix=False)]
    return shlex.split(value)


def _int(name: str, default: int) -> int:
    raw = _env(name)
    try:
        return int(raw) if raw else default
    except ValueError as exc:
        raise ValueError(f"{name} must be a whole number, got {raw!r}") from exc


@dataclass(frozen=True)
class Settings:
    # Azure OpenAI
    azure_endpoint: str
    azure_api_key: str
    azure_deployment: str
    azure_api_version: str
    temperature: float | None

    # Power BI Modeling MCP server
    mcp_command: str
    mcp_args: list[str]
    hidden_tools: frozenset[str]

    # Behaviour
    max_tool_rounds: int
    max_tool_result_chars: int
    system_prompt_file: Path
    log_dir: Path

    def missing_azure_settings(self) -> list[str]:
        required = {
            "AZURE_OPENAI_ENDPOINT": self.azure_endpoint,
            "AZURE_OPENAI_API_KEY": self.azure_api_key,
            "AZURE_OPENAI_DEPLOYMENT": self.azure_deployment,
            "AZURE_OPENAI_API_VERSION": self.azure_api_version,
        }
        return [name for name, value in required.items() if not value]


def load_settings(env_file: Path | None = None) -> Settings:
    """Load settings. Real environment variables win over values in .env."""
    load_dotenv(env_file or PROJECT_ROOT / ".env", override=False)

    command_override = _env("PBI_MCP_COMMAND")
    if command_override:
        # Full custom command, e.g. a locally installed server or a pinned version.
        parts = _split_args(command_override)
        mcp_command, mcp_args = parts[0], parts[1:]
    else:
        mcp_command = "npx"
        mcp_args = ["-y", _env("PBI_MCP_PACKAGE", DEFAULT_MCP_PACKAGE)]
        mcp_args += _split_args(_env("PBI_MCP_SERVER_ARGS", DEFAULT_MCP_SERVER_ARGS))

    temperature_raw = _env("AZURE_OPENAI_TEMPERATURE", "0")
    # Leave AZURE_OPENAI_TEMPERATURE empty for models that reject it (o-series, gpt-5).
    temperature = float(temperature_raw) if temperature_raw else None

    hidden = _env("PBI_MCP_HIDDEN_TOOLS", DEFAULT_HIDDEN_TOOLS)

    return Settings(
        azure_endpoint=_env("AZURE_OPENAI_ENDPOINT"),
        azure_api_key=_env("AZURE_OPENAI_API_KEY"),
        azure_deployment=_env("AZURE_OPENAI_DEPLOYMENT"),
        azure_api_version=_env("AZURE_OPENAI_API_VERSION", "2024-10-21"),
        temperature=temperature,
        mcp_command=mcp_command,
        mcp_args=mcp_args,
        hidden_tools=frozenset(t.strip() for t in hidden.split(",") if t.strip()),
        max_tool_rounds=_int("MAX_TOOL_ROUNDS", 30),
        max_tool_result_chars=_int("MAX_TOOL_RESULT_CHARS", 20000),
        system_prompt_file=Path(
            _env("SYSTEM_PROMPT_FILE") or PROJECT_ROOT / "prompts" / "system_prompt.md"
        ),
        log_dir=Path(_env("LOG_DIR") or PROJECT_ROOT / "logs"),
    )
