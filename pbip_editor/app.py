"""Interactive console: open a PBIP, edit its semantic model with prompts, then save or discard."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading
from pathlib import Path

from .config import PROJECT_ROOT, Settings, load_settings
from .llm_agent import ModelingAgent
from .mcp_session import McpToolError, PowerBIMcpSession
from .pbip_project import DefinitionBackup, PbipError, PbipProject, clean_path_input, resolve_project

HELP = """
Type a request to change the semantic model, for example:
    Add a measure Total Sales = SUM(Sales[Amount]) in the Sales table

Commands:
    save         save all changes to the PBIP files and close
    exit         discard all changes (PBIP files stay as they were) and close
    file <path>  send the text of a file as the request (e.g. file prompts/examples/star_schema_sample.txt)
    \"\"\"          start a multi-line request; finish it with another \"\"\" line
    help         show this help
""".strip("\n")

MULTILINE_FENCE = '"""'


def parse_command(text: str) -> tuple[str, str]:
    """Classify one line of user input as (command, argument)."""
    stripped = text.strip()
    lowered = stripped.lower()
    if not stripped:
        return "empty", ""
    if lowered == "save":
        return "save", ""
    if lowered in ("exit", "quit"):
        return "exit", ""
    if lowered in ("help", "?"):
        return "help", ""
    if stripped == MULTILINE_FENCE:
        return "multiline", ""
    if lowered == "file" or lowered.startswith("file "):
        return "file", clean_path_input(stripped[4:])
    return "prompt", stripped


async def read_line(prompt: str) -> str:
    """input() on a daemon thread, so the MCP connection keeps running while we wait
    and Ctrl+C never leaves a thread blocking the shutdown."""
    loop = asyncio.get_running_loop()
    future: asyncio.Future[str] = loop.create_future()

    def deliver(setter, value) -> None:
        if not future.done():
            setter(value)

    def worker() -> None:
        try:
            value = input(prompt)
        except BaseException as exc:  # EOFError, KeyboardInterrupt
            loop.call_soon_threadsafe(deliver, future.set_exception, exc)
        else:
            loop.call_soon_threadsafe(deliver, future.set_result, value)

    threading.Thread(target=worker, daemon=True).start()
    return await future


async def ask_yes_no(question: str) -> bool:
    try:
        return (await read_line(f"{question} [y/N] ")).strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        return False


async def ask_for_project(initial: str | None) -> PbipProject:
    candidate = initial
    while True:
        if not candidate:
            candidate = await read_line("Full path of the .pbip file: ")
        try:
            return resolve_project(candidate)
        except PbipError as exc:
            print(f"  {exc}")
            candidate = None


async def read_multiline() -> str:
    print(f'  (multi-line mode: finish with a line containing only {MULTILINE_FENCE})')
    lines = []
    while True:
        line = await read_line("... ")
        if line.strip() == MULTILINE_FENCE:
            return "\n".join(lines)
        lines.append(line)


def load_prompt_file(arg: str) -> str | None:
    if not arg:
        print("  Usage: file <path to a text file>")
        return None
    path = Path(arg).expanduser()
    if not path.is_absolute() and not path.exists():
        path = PROJECT_ROOT / path  # also look relative to the project folder
    if not path.is_file():
        print(f"  File not found: {arg}")
        return None
    text = path.read_text(encoding="utf-8").strip()
    print(f"  Sending {path} ({len(text)} characters)")
    return text


def system_prompt(settings: Settings, project: PbipProject) -> str:
    base = settings.system_prompt_file.read_text(encoding="utf-8").strip()
    return f"{base}\n\nThe open semantic model is '{project.semantic_model_dir.name}' from {project.pbip_file.name}."


async def show_tables(mcp: PowerBIMcpSession) -> None:
    """Best effort: print the table names so the user can see the right model is open."""
    try:
        text = await mcp.call_operation("table_operations", {"operation": "List"})
        data = json.loads(text)
        rows = data.get("data") or data.get("tables") or data.get("result") or []
        names = [r.get("name") or r.get("Name") for r in rows if isinstance(r, dict)]
        names = [n for n in names if n]
        print(f"Tables ({len(names)}): {', '.join(names) if names else '(none)'}")
    except (McpToolError, ValueError, AttributeError):
        pass


async def edit_session(project: PbipProject, settings: Settings, verbose: bool) -> bool:
    """Run the prompt loop. Returns True if changes were saved."""
    backup = DefinitionBackup(project)
    saved = False
    try:
        print("Starting the Power BI Modeling MCP server (the first run downloads it)...")
        async with PowerBIMcpSession(settings) as mcp:
            await mcp.connect_folder(project.definition_dir)
            print(f"Opened '{project.name}' in the background (no Power BI Desktop window needed).")
            print(f"Semantic model: {project.definition_dir}")
            await show_tables(mcp)

            agent = ModelingAgent(settings, mcp, system_prompt(settings, project), verbose=verbose)
            print(f"{len(agent.tools)} modeling tools available.\n")
            print(HELP)
            print("\n>>> Type 'save' to save the PBIP changes and close, or 'exit' to discard them and close.")

            while True:
                try:
                    line = await read_line("\nYou> ")
                except (EOFError, KeyboardInterrupt):
                    print("\nInput closed: discarding changes.")
                    break

                command, arg = parse_command(line)
                if command == "empty":
                    continue
                if command == "help":
                    print(HELP)
                    continue

                if command == "save":
                    try:
                        await mcp.export_to_folder(project.definition_dir)
                    except McpToolError as exc:
                        print(f"Save failed, nothing was closed: {exc}")
                        print("Try 'save' again, or 'exit' to discard.")
                        continue
                    saved = True
                    changes = backup.changes_on_disk()
                    if changes:
                        print(f"\nSaved. {len(changes)} file(s) changed in {project.definition_dir.name}:")
                        for name in changes:
                            print(f"   {name}")
                        print(f"Backup of the previous version: {backup.copy}")
                    else:
                        print("\nSaved. No files changed on disk.")
                    break

                if command == "exit":
                    if agent.tool_calls_made and not await ask_yes_no("Discard all changes?"):
                        continue
                    break

                if command == "multiline":
                    request = await read_multiline()
                elif command == "file":
                    request = load_prompt_file(arg)
                else:
                    request = arg
                if not request or not request.strip():
                    continue

                print("Working...")
                try:
                    answer = await agent.send(request)
                except McpToolError as exc:
                    answer = f"MCP error: {exc}"
                print(f"\nAssistant> {answer}")
                print("\n(type 'save' to save and close, 'exit' to discard and close)")
    finally:
        # Runs after the server has stopped, also on errors and Ctrl+C.
        if not saved:
            if backup.changes_on_disk():
                backup.restore()
                print("Changes discarded: the PBIP files were restored to their original state.")
            else:
                print("Changes discarded: the PBIP files were not modified.")
            backup.delete()
    return saved


async def list_tools(settings: Settings) -> None:
    async with PowerBIMcpSession(settings) as mcp:
        hidden = settings.hidden_tools
        for tool in mcp.tools:
            mark = " (used by the app, hidden from the LLM)" if tool.name in hidden else ""
            print(f"{tool.name}{mark}\n    {(tool.description or '').strip()[:300]}\n")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="pbip_editor",
        description="Edit the semantic model of a PBIP project with prompts, through the Power BI Modeling MCP server.",
    )
    parser.add_argument("pbip", nargs="?", help="full path of the .pbip file (asked if omitted)")
    parser.add_argument("--verbose", "-v", action="store_true", help="show full tool arguments and results")
    parser.add_argument("--list-tools", action="store_true", help="list the MCP server's tools and exit")
    parser.add_argument("--env-file", type=Path, help="settings file to use instead of .env")
    return parser.parse_args(argv)


async def async_main(args: argparse.Namespace) -> int:
    settings = load_settings(args.env_file)
    if args.list_tools:
        await list_tools(settings)
        return 0

    missing = settings.missing_azure_settings()
    if missing:
        print("Missing settings: " + ", ".join(missing))
        print("Copy .env.example to .env and fill in your Azure OpenAI values.")
        return 2
    if not settings.system_prompt_file.is_file():
        print(f"System prompt file not found: {settings.system_prompt_file}")
        return 2

    project = await ask_for_project(args.pbip)
    print(f"\nPBIP:           {project.pbip_file}")
    print(f"Semantic model: {project.semantic_model_dir.name}")
    print("Close this project in Power BI Desktop if it is open, or Desktop may overwrite the changes.\n")

    saved = await edit_session(project, settings, args.verbose)
    if saved and os.name == "nt" and await ask_yes_no("Open the PBIP in Power BI Desktop now?"):
        os.startfile(project.pbip_file)  # type: ignore[attr-defined]  # Windows only
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return asyncio.run(async_main(args))
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130
    except (PbipError, McpToolError) as exc:
        print(f"\nError: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
