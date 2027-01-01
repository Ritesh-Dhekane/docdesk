import shutil
from pathlib import Path

import pytest

from docdesk.cli import main

EVAL = Path(__file__).resolve().parent.parent / "eval" / "samples"


def run(data: Path, *args: str) -> int:
    return main(["--data-dir", str(data), *args])


def test_add_folder_review_ask_export(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    inbox = tmp_path / "inbox"
    shutil.copytree(EVAL / "tuning", inbox)
    (inbox / "photo.jpg").write_bytes(b"\xff\xd8\xff")
    data = tmp_path / "data"
    assert run(data, "add", str(inbox)) == 0
    out = capsys.readouterr()
    assert "scanned image" in out.err and "photo.jpg" in out.err  # said clearly, not silently dropped
    assert "20 read, 1 skipped" in out.out
    assert run(data, "review") == 0
    assert "need a person" in capsys.readouterr().out
    assert run(data, "ask", "What is the boiling point of nitrogen?") == 0
    assert "could not find" in capsys.readouterr().out
    target = tmp_path / "out.csv"
    assert run(data, "export", str(target)) == 0
    assert target.read_text(encoding="utf-8-sig").startswith("file,type,status")
    assert run(data, "show", "999") == 1
    assert run(data, "correct", "1", "total=abc") == 1
    assert "must be a number" in capsys.readouterr().err
