import json
import shutil

import pytest

from pbip_editor.pbip_project import (
    DefinitionBackup,
    PbipError,
    changed_files,
    clean_path_input,
    resolve_project,
)


def test_clean_path_input_strips_windows_quotes():
    assert clean_path_input('  "C:\\Reports\\Sales.pbip"  ') == "C:\\Reports\\Sales.pbip"
    assert clean_path_input("'/tmp/a.pbip'") == "/tmp/a.pbip"
    assert clean_path_input("plain.pbip") == "plain.pbip"


def test_resolve_from_pbip_file(sample_pbip):
    project = resolve_project(sample_pbip)
    assert project.name == "Sample"
    assert project.semantic_model_dir.name == "Sample.SemanticModel"
    assert (project.definition_dir / "model.tmdl").is_file()


def test_resolve_from_quoted_path_and_folder(sample_pbip):
    assert resolve_project(f'"{sample_pbip}"').pbip_file == sample_pbip.resolve()
    assert resolve_project(sample_pbip.parent).pbip_file == sample_pbip.resolve()


def test_resolve_follows_pbir_reference_to_other_name(sample_pbip):
    root = sample_pbip.parent
    (root / "Sample.SemanticModel").rename(root / "Shared.SemanticModel")
    pbir = root / "Sample.Report" / "definition.pbir"
    pbir.write_text(json.dumps({"version": "4.0", "datasetReference": {"byPath": {"path": "../Shared.SemanticModel"}}}))
    assert resolve_project(sample_pbip).semantic_model_dir.name == "Shared.SemanticModel"


def test_resolve_falls_back_to_semanticmodel_folder(sample_pbip):
    (sample_pbip.parent / "Sample.Report" / "definition.pbir").unlink()
    assert resolve_project(sample_pbip).semantic_model_dir.name == "Sample.SemanticModel"


def test_live_connection_report_is_rejected(sample_pbip):
    pbir = sample_pbip.parent / "Sample.Report" / "definition.pbir"
    pbir.write_text(json.dumps({"version": "4.0", "datasetReference": {"byConnection": {"connectionString": "x"}}}))
    with pytest.raises(PbipError, match="live connection"):
        resolve_project(sample_pbip)


def test_tmsl_model_gives_clear_message(sample_pbip):
    model_dir = sample_pbip.parent / "Sample.SemanticModel"
    shutil.rmtree(model_dir / "definition")
    (model_dir / "model.bim").write_text("{}")
    with pytest.raises(PbipError, match="TMDL"):
        resolve_project(sample_pbip)


def test_wrong_inputs(tmp_path):
    with pytest.raises(PbipError, match="not found"):
        resolve_project(tmp_path / "missing.pbip")
    (tmp_path / "notes.txt").write_text("x")
    with pytest.raises(PbipError, match="Not a .pbip"):
        resolve_project(tmp_path / "notes.txt")
    with pytest.raises(PbipError, match="No .pbip"):
        resolve_project(tmp_path)
    with pytest.raises(PbipError, match="No path"):
        resolve_project("  ")


def test_backup_detects_and_restores_changes(sample_pbip, tmp_path):
    project = resolve_project(sample_pbip)
    backup = DefinitionBackup(project, backup_root=tmp_path / "backups")
    sales = project.definition_dir / "tables" / "Sales.tmdl"
    original = sales.read_text()

    sales.write_text(original + "\n\tmeasure X = 1\n")
    (project.definition_dir / "tables" / "New.tmdl").write_text("table New\n")
    assert backup.changes_on_disk() == ["tables/New.tmdl", "tables/Sales.tmdl"]

    backup.restore()
    assert backup.changes_on_disk() == []
    assert sales.read_text() == original
    assert not (project.definition_dir / "tables" / "New.tmdl").exists()

    backup.delete()
    assert not backup.folder.exists()


def test_changed_files():
    assert changed_files({"a": "1", "b": "2"}, {"a": "1", "b": "3", "c": "4"}) == ["b", "c"]
