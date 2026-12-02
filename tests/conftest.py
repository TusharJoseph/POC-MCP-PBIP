import shutil
from pathlib import Path

import pytest

FIXTURE = Path(__file__).parent / "fixtures" / "Sample"


@pytest.fixture
def sample_pbip(tmp_path: Path) -> Path:
    """A fresh copy of the sample PBIP project; returns the .pbip file path."""
    target = tmp_path / "Sample"
    shutil.copytree(FIXTURE, target)
    return target / "Sample.pbip"
