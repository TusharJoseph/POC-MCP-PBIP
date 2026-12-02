"""Runs against the real Power BI Modeling MCP server (needs Node.js and internet).

Run with:  python -m pytest -m integration
"""

import asyncio
import shutil

import pytest

from pbip_editor.config import load_settings
from pbip_editor.mcp_session import PowerBIMcpSession
from pbip_editor.pbip_project import DefinitionBackup, resolve_project

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("npx") is None, reason="Node.js / npx not installed"),
]

CREATE_MEASURE = {
    "operation": "Create",
    "definitions": [{"tableName": "Sales", "name": "Total Amount", "expression": "SUM(Sales[Amount])"}],
}


def test_changes_stay_in_memory_until_export(sample_pbip, tmp_path):
    project = resolve_project(sample_pbip)
    backup = DefinitionBackup(project, backup_root=tmp_path / "backups")

    async def scenario():
        async with PowerBIMcpSession(load_settings()) as mcp:
            await mcp.connect_folder(project.definition_dir)
            await mcp.call_operation("measure_operations", CREATE_MEASURE)
            assert backup.changes_on_disk() == []  # nothing written yet ('exit' path)
            await mcp.export_to_folder(project.definition_dir)  # 'save' path

    asyncio.run(scenario())
    assert backup.changes_on_disk() == ["tables/Sales.tmdl"]
    assert "measure 'Total Amount' = SUM(Sales[Amount])" in (
        project.definition_dir / "tables" / "Sales.tmdl"
    ).read_text()
