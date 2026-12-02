"""Find the semantic model behind a .pbip file, and back it up / restore it."""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


class PbipError(Exception):
    """The PBIP project cannot be used (missing files, wrong format, ...)."""


@dataclass(frozen=True)
class PbipProject:
    pbip_file: Path
    semantic_model_dir: Path
    definition_dir: Path  # the TMDL folder the MCP server opens and saves

    @property
    def name(self) -> str:
        return self.pbip_file.stem

    @property
    def root(self) -> Path:
        return self.pbip_file.parent


def clean_path_input(raw: str) -> str:
    """Strip spaces and the quotes that Windows 'Copy as path' adds."""
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PbipError(f"Could not read {path}: {exc}") from exc


def find_pbip_file(path: Path) -> Path:
    """Accept a .pbip file, or a folder that holds exactly one .pbip file."""
    path = path.expanduser()
    if path.is_dir():
        files = sorted(path.glob("*.pbip"))
        if len(files) == 1:
            return files[0].resolve()
        if not files:
            raise PbipError(f"No .pbip file found in folder: {path}")
        names = ", ".join(f.name for f in files)
        raise PbipError(f"Several .pbip files in {path} ({names}). Give the full file path.")
    if not path.is_file():
        raise PbipError(f"File not found: {path}")
    if path.suffix.lower() != ".pbip":
        raise PbipError(f"Not a .pbip file: {path}")
    return path.resolve()


def _model_dir_from_report(report_dir: Path) -> Path | None:
    """Read <Report>/definition.pbir to find the semantic model it points to."""
    pbir = report_dir / "definition.pbir"
    if not pbir.is_file():
        return None
    reference = _read_json(pbir).get("datasetReference") or {}
    relative = (reference.get("byPath") or {}).get("path")
    if relative:
        return (report_dir / relative).resolve()
    if reference.get("byConnection"):
        raise PbipError(
            f"The report in {report_dir.name} uses a live connection to a published "
            "semantic model, so there is no local model to edit."
        )
    return None


def _candidate_model_dirs(pbip_file: Path) -> list[Path]:
    root = pbip_file.parent
    candidates: list[Path] = []
    for artifact in _read_json(pbip_file).get("artifacts") or []:
        report_path = (artifact.get("report") or {}).get("path")
        if report_path:
            model_dir = _model_dir_from_report((root / report_path).resolve())
            if model_dir:
                candidates.append(model_dir)
        dataset_path = (artifact.get("dataset") or artifact.get("semanticModel") or {}).get("path")
        if dataset_path:
            candidates.append((root / dataset_path).resolve())
    return candidates


def resolve_project(raw_path: str | Path) -> PbipProject:
    """Turn the path the user typed into a PbipProject, or raise PbipError."""
    text = clean_path_input(str(raw_path))
    if not text:
        raise PbipError("No path given.")
    pbip_file = find_pbip_file(Path(text))

    model_dir = next((d for d in _candidate_model_dirs(pbip_file) if d.is_dir()), None)
    if model_dir is None:
        # Fallback: look for *.SemanticModel next to the .pbip file.
        found = sorted(p for p in pbip_file.parent.glob("*.SemanticModel") if p.is_dir())
        same_name = [p for p in found if p.stem == pbip_file.stem]
        if same_name:
            model_dir = same_name[0]
        elif len(found) == 1:
            model_dir = found[0]
        elif not found:
            raise PbipError(f"No *.SemanticModel folder found next to {pbip_file.name}.")
        else:
            names = ", ".join(p.name for p in found)
            raise PbipError(f"Cannot tell which semantic model to use: {names}.")

    definition_dir = model_dir / "definition"
    if not definition_dir.is_dir():
        if (model_dir / "model.bim").is_file():
            raise PbipError(
                f"{model_dir.name} is saved as model.bim (TMSL). This app needs TMDL. In "
                "Power BI Desktop, turn on File > Options and settings > Options > Preview "
                "features > 'Store semantic model using TMDL format', then save the project again."
            )
        raise PbipError(f"No 'definition' folder in {model_dir}.")
    if not any(definition_dir.rglob("*.tmdl")):
        raise PbipError(f"No .tmdl files in {definition_dir}.")

    return PbipProject(pbip_file, model_dir, definition_dir)


def snapshot(folder: Path) -> dict[str, str]:
    """Hash every file in the folder, so real changes on disk can be detected."""
    return {
        p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def changed_files(before: dict[str, str], after: dict[str, str]) -> list[str]:
    return sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))


class DefinitionBackup:
    """A copy of the TMDL folder taken before editing, used to undo on 'exit'."""

    def __init__(self, project: PbipProject, backup_root: Path | None = None):
        self.source = project.definition_dir
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        root = backup_root or Path(tempfile.gettempdir()) / "pbip-editor-backups"
        self.folder = root / f"{project.name}-{stamp}"
        self.copy = self.folder / "definition"
        shutil.copytree(self.source, self.copy)
        self.original = snapshot(self.source)

    def changes_on_disk(self) -> list[str]:
        return changed_files(self.original, snapshot(self.source))

    def restore(self) -> None:
        """Put the TMDL folder back exactly as it was when the backup was taken."""
        try:
            shutil.rmtree(self.source)
            shutil.copytree(self.copy, self.source)
        except OSError as exc:
            raise PbipError(
                f"Could not restore {self.source}: {exc}. "
                f"Copy the backup back by hand from {self.copy}"
            ) from exc

    def delete(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)
