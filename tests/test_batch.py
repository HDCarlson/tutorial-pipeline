import threading
from pathlib import Path

import pytest
from pypdf import PdfWriter

from pipeline import batch, config
from pipeline.batch import (DONE, DRAFTED, FAILED, PAUSED, BatchRunner, load_queue, make_job,
                            parse_cli_item, split_specs)
from pipeline.llm import UsageLimitError


@pytest.fixture()
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "out")
    return tmp_path


def _pdf(path: Path, n: int) -> Path:
    w = PdfWriter()
    for _ in range(n):
        w.add_blank_page(width=100, height=100)
    with path.open("wb") as f:
        w.write(f)
    return path


def test_split_specs():
    assert split_specs(12, 5) == ["1-5", "6-10", "11-12"]
    assert split_specs(11, 5) == ["1-5", "6-10", "11"]
    assert split_specs(3, 10) == ["1-3"]


def test_parse_cli_item():
    assert parse_cli_item("notes.pdf@1-5, 8") == (Path("notes.pdf"), "1-5, 8")
    assert parse_cli_item(r"C:\notes\a.pdf") == (Path(r"C:\notes\a.pdf"), "")
    assert parse_cli_item("me@school.pdf") == (Path("me@school.pdf"), "")


def test_make_job_names_and_validation(out):
    pdf = _pdf(out / "Lecture 4.pdf", 10)
    taken: set[str] = set()
    a = make_job(pdf, "1-5", taken)
    b = make_job(pdf, "1-5", taken)
    c = make_job(pdf, "", taken)
    assert (a.name, b.name, c.name) == ("lecture-4-p1-5", "lecture-4-p1-5-2", "lecture-4")
    with pytest.raises(ValueError):
        make_job(pdf, "9-12", taken)  # beyond page 10
    md = out / "n.md"
    md.write_text("# hi")
    with pytest.raises(ValueError):
        make_job(md, "1-2", taken)


def test_runner_parallel_and_usage_limit(out, monkeypatch):
    """Up to `parallel` jobs at once; after a usage limit no new job starts and the rest pause."""
    pdf = _pdf(out / "a.pdf", 8)
    taken: set[str] = set()
    jobs = [make_job(pdf, s, taken) for s in split_specs(8, 1)]  # 8 jobs
    running, peak, lock = 0, 0, threading.Lock()
    calls = []

    def fake_storyboard(project, *args, **kwargs):
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
            calls.append(project.name)
            n = len(calls)
        try:
            import time
            time.sleep(0.2)
            if n == 4:
                raise UsageLimitError("Claude subscription limit: You've hit your limit")
            from pipeline.models import CaptionBeat, SceneSpec, Storyboard
            return Storyboard(title="t", summary="s", scenes=[SceneSpec(
                title="a", learning_goal="g", visual_plan="v", est_seconds=10,
                captions=[CaptionBeat(text="x", visual_cue="y")])])
        finally:
            with lock:
                running -= 1

    monkeypatch.setattr(batch, "create_storyboard", fake_storyboard)
    runner = BatchRunner(jobs, build_videos=False, parallel=3, quality="l", say=lambda m: None)
    runner.run()
    assert peak <= 3
    assert runner.limit_hit
    statuses = [j.status for j in jobs]
    assert statuses.count(PAUSED) >= 1 and DONE not in statuses
    assert len(calls) < 8  # stopped starting new jobs
    assert all(s in (DRAFTED, PAUSED) for s in statuses)
    # queue persisted; running again skips drafted jobs and resumes paused ones
    assert [j.status for j in load_queue()] == statuses
    calls.clear()
    def counting(project, *args, **kwargs):
        calls.append(project.name)
        return _ok()

    monkeypatch.setattr(batch, "create_storyboard", counting)
    runner2 = BatchRunner(load_queue(), build_videos=False, parallel=5, quality="l", say=lambda m: None)
    runner2.run()
    assert all(j.status == DRAFTED for j in runner2.jobs)
    assert len(calls) == statuses.count(PAUSED)


def _ok():
    from pipeline.models import CaptionBeat, SceneSpec, Storyboard
    return Storyboard(title="t", summary="s", scenes=[SceneSpec(
        title="a", learning_goal="g", visual_plan="v", est_seconds=10,
        captions=[CaptionBeat(text="x", visual_cue="y")])])


def test_failed_job_does_not_stop_batch(out, monkeypatch):
    pdf = _pdf(out / "b.pdf", 2)
    taken: set[str] = set()
    jobs = [make_job(pdf, "1", taken), make_job(pdf, "2", taken)]

    def sb(project, *args, **kwargs):
        if project.name.endswith("p1"):
            raise RuntimeError("boom")
        return _ok()

    monkeypatch.setattr(batch, "create_storyboard", sb)
    BatchRunner(jobs, build_videos=False, parallel=2, quality="l", say=lambda m: None).run()
    assert [j.status for j in jobs] == [FAILED, DRAFTED]
    assert jobs[0].message == "boom"
