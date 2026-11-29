from pathlib import Path

import numpy as np
import pytest

from pipeline import config, pacing, render
from pipeline.config import Project
from pipeline.pacing import Pacing
from pipeline.state import State, file_hash


def _make_video(path: Path, plan: list[tuple[str, float]], fps: int = 30) -> None:
    """plan: [("move", seconds) | ("still", seconds) | ("tiny", seconds)]"""
    import av

    with av.open(str(path), "w") as out:
        stream = out.add_stream("libx264", rate=fps)
        stream.width, stream.height, stream.pix_fmt = 320, 180, "yuv420p"
        x = 10
        for kind, secs in plan:
            for _ in range(int(secs * fps)):
                img = np.zeros((180, 320, 3), np.uint8)
                if kind == "move":
                    x = (x + 4) % 260
                    img[60:120, x:x + 50] = 255          # big moving square
                elif kind == "tiny":
                    x = (x + 1) % 300
                    img[90:92, x:x + 2] = 255            # a 2x2 dot creeping along
                else:
                    img[60:120, x:x + 50] = 255          # same frame every time
                for packet in stream.encode(av.VideoFrame.from_ndarray(img, format="rgb24")):
                    out.mux(packet)
        for packet in stream.encode():
            out.mux(packet)


@pytest.mark.parametrize("fps", [15, 60])
def test_analyze_finds_still_stretch(tmp_path, fps):
    video = tmp_path / "v.mp4"
    _make_video(video, [("move", 2), ("still", 3), ("move", 3)], fps=fps)
    r = pacing.analyze(video)
    assert len(r.still_runs) == 1
    a, b = r.still_runs[0]
    assert 1.8 <= a <= 2.3 and 2.6 <= b - a <= 3.2
    assert r.needs_rework()  # 3 s still > 2 s limit
    text = r.describe([{"text": "Look here", "start": 1.0, "end": 6.0}])
    assert "COMPLETELY STILL" in text and "caption 1" in text


def test_analyze_dynamic_video_passes(tmp_path):
    video = tmp_path / "v.mp4"
    _make_video(video, [("move", 6)])
    r = pacing.analyze(video)
    assert r.still_runs == [] and r.low_motion_share < 0.1 and not r.needs_rework()


def test_tiny_motion_counts_as_low_motion(tmp_path):
    video = tmp_path / "v.mp4"
    _make_video(video, [("tiny", 6)])
    r = pacing.analyze(video)
    assert r.low_motion_share > 0.9 and r.needs_rework() and r.low_motion_runs


# ------------------------------------------------------------------ rework keep / revert ---
@pytest.fixture()
def scene(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(config, "PACING_REWORK", True)
    project = Project("p")
    project.scenes_dir.mkdir(parents=True)
    project.renders_dir.mkdir(parents=True)
    src = project.scenes_dir / "scene_01.py"
    src.write_text("ORIGINAL")
    (project.renders_dir / "scene_01.mp4").write_bytes(b"original video")
    state = State(project)
    state.update("scene_01", code_hash=file_hash(src),
                 render={"code_hash": file_hash(src), "quality": "l", "status": "ok"})
    return project, src, state


SLOW = Pacing(duration=30, still_runs=[(5, 9)], low_motion_share=0.6)
FAST = Pacing(duration=30, still_runs=[], low_motion_share=0.2)


def _patch(monkeypatch, analyses, render_ok=True):
    results = iter(analyses)
    monkeypatch.setattr(render.pacing, "analyze", lambda p: next(results))
    monkeypatch.setattr(render, "pace_scene", lambda *a: "REWORKED")

    def fake_render(project, sb, index, quality, state, say=print, quiet=False):
        if render_ok:
            (project.renders_dir / "scene_01.mp4").write_bytes(b"new video")
            src = project.scenes_dir / "scene_01.py"
            state.update("scene_01", render={"code_hash": file_hash(src), "quality": quality,
                                              "status": "ok"})
        return render_ok

    monkeypatch.setattr(render, "_render_with_fixes", fake_render)


def test_rework_kept_when_more_dynamic(scene, monkeypatch):
    project, src, state = scene
    _patch(monkeypatch, [SLOW, FAST])
    render._check_pacing(project, None, 0, "l", state, say=lambda m: None)
    assert src.read_text() == "REWORKED"
    assert (project.renders_dir / "scene_01.mp4").read_bytes() == b"new video"
    assert state.scene("scene_01")["pacing_checked"] == file_hash(src)
    assert not list(project.renders_dir.glob("*.bak"))


@pytest.mark.parametrize("render_ok", [True, False])
def test_rework_reverted_when_not_better_or_broken(scene, monkeypatch, render_ok):
    project, src, state = scene
    _patch(monkeypatch, [SLOW, SLOW], render_ok=render_ok)
    render._check_pacing(project, None, 0, "l", state, say=lambda m: None)
    assert src.read_text() == "ORIGINAL"
    assert (project.renders_dir / "scene_01.mp4").read_bytes() == b"original video"
    st = state.scene("scene_01")
    assert st["render"]["code_hash"] == file_hash(src) and st["pacing_checked"] == file_hash(src)
    # checked once: a second call does nothing (no second rework)
    _patch(monkeypatch, [])
    render._check_pacing(project, None, 0, "l", state, say=lambda m: None)


def test_dynamic_scene_not_reworked(scene, monkeypatch):
    project, src, state = scene
    _patch(monkeypatch, [FAST])
    monkeypatch.setattr(render, "pace_scene", lambda *a: pytest.fail("should not rework"))
    render._check_pacing(project, None, 0, "l", state, say=lambda m: None)
    assert src.read_text() == "ORIGINAL"
