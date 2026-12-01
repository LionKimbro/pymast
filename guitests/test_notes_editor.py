"""Exercise each editor scenario in a fresh Tk application process."""

from pathlib import Path
import subprocess
import sys

import pytest


pytest.importorskip("tkinter")
pytest.importorskip("pymast_notes.editor")


@pytest.mark.parametrize("scenario", ["close-save", "failed-save"])
def test_notes_editor(scenario, tmp_path):
    driver = Path(__file__).with_name("drive_notes_editor.py")
    result = subprocess.run(
        [sys.executable, str(driver), scenario, str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if result.returncode == 77:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr or result.stdout
