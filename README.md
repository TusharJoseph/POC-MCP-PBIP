# PBIP MCP Editor

Edit the **semantic model of a Power BI project (PBIP)** with plain-language prompts. The app uses Azure OpenAI and the
[Power BI Modeling MCP server](https://github.com/microsoft/powerbi-modeling-mcp). Power BI Desktop is not needed.

```
Full path of the .pbip file: "C:\Reports\Sales\Sales.pbip"
Opened 'Sales' in the background (no Power BI Desktop window needed).
Tables (4): DimDate, DimProduct, FactSales, ...

You> Add a measure Total Sales = SUM(FactSales[SalesAmount]) in FactSales
  -> measure_operations {"request": {"operation": "Create", ...}}
     ok: Succeeded (the server returned no details).
Assistant> Created measure 'Total Sales' in FactSales. Type 'save' to keep it or 'exit' to discard.

You> save
Saved. 1 file(s) changed in definition:
   tables/FactSales.tmdl
```

## How it works

1. You give the full path of a `.pbip` file (or its folder). The app reads the `.pbip` and the report's
   `definition.pbir` to find the matching `*.SemanticModel/definition` TMDL folder.
2. The app backs up that folder, then starts the MCP server and opens the folder with `ConnectFolder`.
   The model is loaded **in memory, in the background**.
3. Each prompt goes to Azure OpenAI. The model calls the MCP modeling tools (tables, columns, measures,
   relationships and so on) until the request is done. Changes stay in memory.
4. When you finish:
   * **`save`** writes the model back to the TMDL files (`ExportToTmdlFolder`) and closes.
   * **`exit`** closes without writing. If anything changed on disk anyway, the backup is restored, so the PBIP is
     left exactly as it was.

The LLM cannot connect, disconnect or save by itself. Those tools are hidden from it, and the app does those steps.

## Prerequisites

| Need | Why |
|---|---|
| Windows 10/11 (recommended) | Same machine as Power BI Desktop. The server also runs on Linux/macOS for folder editing. |
| Python 3.10+ | Runs the app |
| Node.js 18+ (includes `npx`) | Downloads and runs `@microsoft/powerbi-modeling-mcp` |
| An Azure OpenAI deployment that supports tool calling | For example gpt-4o, gpt-4o-mini, gpt-4.1 |
| A PBIP saved in **TMDL** format | Desktop: *File > Options and settings > Options > Preview features > Store semantic model using TMDL format*, then save again |

## Setup (VS Code, PowerShell)

```powershell
git clone <your repo url> pbip-mcp-editor
cd pbip-mcp-editor
code .

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt

Copy-Item .env.example .env   # then open .env and fill in the Azure OpenAI values
```

In VS Code, choose the `.venv` interpreter (*Python: Select Interpreter*).

## Run

* **VS Code:** Run and Debug (F5) > **PBIP Editor**. Use **PBIP Editor (verbose)** to see full tool calls, or
  **List MCP tools** to check the server.
* **Terminal:**

```powershell
python -m pbip_editor                              # asks for the .pbip path
python -m pbip_editor "C:\Reports\Sales\Sales.pbip"
python -m pbip_editor --verbose
python -m pbip_editor --list-tools                 # list the MCP server's tools (no Azure settings needed)
```

Tip: in File Explorer, Shift + right-click the `.pbip` file and choose **Copy as path**. You can paste it with the quotes.

**Close the project in Power BI Desktop first.** If Desktop has it open, it will not see the changes, and saving
from Desktop later would overwrite them.

### Commands at the `You>` prompt

| Command | What it does |
|---|---|
| any text | A modeling request, sent to the LLM |
| `save` | Save all changes to the PBIP files and close |
| `exit` (or `quit`) | Discard all changes and close. If changes were made, it asks you to confirm |
| `file <path>` | Send the contents of a text file as the request, e.g. `file prompts/examples/star_schema_sample.txt` |
| `"""` | Start a multi-line request; end it with another `"""` line |
| `help` | Show the commands |

Ctrl+C at any time = discard and close.

After a `save`, the previous version stays in `%TEMP%\pbip-editor-backups\` in case you need to roll back.
On Windows the app also offers to open the saved project in Power BI Desktop.

## Project structure

```
pbip-mcp-editor/
├── pbip_editor/
│   ├── __main__.py        # entry point: python -m pbip_editor
│   ├── app.py             # console loop: ask path, prompts, save / exit
│   ├── config.py          # settings from .env / environment variables
│   ├── pbip_project.py    # find the TMDL folder from a .pbip, backup / restore
│   ├── mcp_session.py     # start the MCP server, call tools, convert tool schemas for OpenAI
│   └── llm_agent.py       # Azure OpenAI tool-calling loop
├── prompts/
│   ├── system_prompt.md   # instructions for the LLM (edit to tune behaviour)
│   └── examples/star_schema_sample.txt
├── tests/                 # pytest unit tests + one integration test against the real MCP server
│   └── fixtures/Sample/   # minimal PBIP used by the tests (model only, not meant to open in Desktop)
├── .vscode/               # launch configurations and settings
├── .env.example           # copy to .env (git-ignored)
├── azure-pipelines.yml    # Azure DevOps CI (unit tests)
├── .github/workflows/ci.yml  # GitHub Actions CI (unit tests)
├── requirements.txt / requirements-dev.txt / pyproject.toml
```

## Settings (`.env`)

| Variable | Default | Notes |
|---|---|---|
| `AZURE_OPENAI_ENDPOINT` / `_API_KEY` / `_DEPLOYMENT` | (required) | |
| `AZURE_OPENAI_API_VERSION` | `2024-10-21` | |
| `AZURE_OPENAI_TEMPERATURE` | `0` | Leave empty for models that reject it (o-series, gpt-5) |
| `PBI_MCP_PACKAGE` | `@microsoft/powerbi-modeling-mcp@latest` | **Pin a tested version** for the team (the server is in preview and changes) |
| `PBI_MCP_SERVER_ARGS` | `--start --accept-eula --skipconfirmation` | `--skipconfirmation` is safe here because nothing is written until `save` |
| `PBI_MCP_COMMAND` | | Replace the whole server command |
| `PBI_MCP_HIDDEN_TOOLS` | `connection_operations,database_operations` | Tools the LLM may not call |
| `MAX_TOOL_ROUNDS` | `30` | Stops endless retry loops |

## Tests

```powershell
python -m pytest                 # unit tests (fast, no network)
python -m pytest -m integration  # also runs against the real MCP server (needs Node.js + internet)
```

## Commit to Azure DevOps or GitHub

```powershell
git init
git add .
git commit -m "Initial PBIP MCP editor"
git branch -M main
git remote add origin <https://dev.azure.com/org/project/_git/repo  or  https://github.com/you/repo.git>
git push -u origin main
```

`.env`, `.venv/` and `logs/` are git-ignored, so the API key is never committed.
In Azure DevOps, create a pipeline from the existing `azure-pipelines.yml`. GitHub Actions picks up
`.github/workflows/ci.yml` automatically.

## Limits

* Only the **semantic model** is edited (tables, columns, measures, relationships, roles and so on). Report pages and
  visuals are not touched.
* There is no engine in folder mode, so the LLM cannot refresh data or run DAX queries. New tables get their
  data the next time the project is refreshed in Desktop or the service.
* Results depend on the LLM. Review the changed `.tmdl` files (for example with `git diff`) before you commit.

## Troubleshooting

* **`'npx' was not found`**: install Node.js LTS and open a new terminal or restart VS Code.
* **TMSL / `model.bim` message**: re-save the project in TMDL format (see Prerequisites).
* **Server problems**: see `logs/mcp-server.log`. Run `python -m pbip_editor --list-tools` to check that the server starts.
* **`temperature` not supported**: set `AZURE_OPENAI_TEMPERATURE=` (empty) in `.env`.
