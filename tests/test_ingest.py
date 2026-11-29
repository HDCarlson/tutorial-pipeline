from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

from pipeline import config
from pipeline.config import Project
from pipeline.ingest import describe_pages, import_notes, parse_pages


@pytest.mark.parametrize("spec,expected", [
    ("", [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]),
    ("all", list(range(10))),
    ("3", [2]),
    ("1-3, 5", [0, 1, 2, 4]),
    ("8-", [7, 8, 9]),
    ("-2", [0, 1]),
    ("5 2-3 3", [1, 2, 4]),
])
def test_parse_pages(spec, expected):
    assert parse_pages(spec, 10) == expected


@pytest.mark.parametrize("spec", ["0", "11", "4-2", "abc", "1-3-5", "-"])
def test_parse_pages_errors(spec):
    with pytest.raises(ValueError):
        parse_pages(spec, 10)


def test_describe_pages():
    assert describe_pages([0, 1, 2, 4, 7, 8]) == "1-3, 5, 8-9"


def test_import_subset(tmp_path, monkeypatch):
    src = tmp_path / "lecture.pdf"
    w = PdfWriter()
    for _ in range(6):
        w.add_blank_page(width=200, height=200)
    with src.open("wb") as f:
        w.write(f)
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "out")
    project = Project("t")
    dest = import_notes(src, project, "2-3, 6")
    assert len(PdfReader(str(dest)).pages) == 3
    with pytest.raises(ValueError):
        import_notes(Path(__file__), project, "1-2")  # .py unsupported
