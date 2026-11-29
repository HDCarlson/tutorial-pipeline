"""Stage 3: render each scene with manim; on failure ask Claude to fix it (up to MAX_FIX_ATTEMPTS)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from . import config
from . import pacing
from .codegen import fix_scene, pace_scene
from .config import Project
from .llm import ClaudeError, UsageLimitError
from .models import Storyboard
from .state import State, file_hash

RENDER_TIMEOUT_S = 30 * 60


def _log(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} =====\n{text}\n")


def run_manim(project: Project, stem: str, quality: str) -> tuple[bool, str]:
    """Render scenes/<stem>.py -> renders/<stem>.mp4. Returns (ok, output tail)."""
    src = project.scenes_dir / f"{stem}.py"
    project.renders_dir.mkdir(parents=True, exist_ok=True)
    cap_log = project.renders_dir / f"{stem}.captions.json"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(config.ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["PIPELINE_CAPTION_LOG"] = str(cap_log)
    env["COLUMNS"] = "200"  # stop rich from wrapping tracebacks into unreadable columns
    cmd = [
        sys.executable, "-m", "manim", "render", config.QUALITY_FLAGS[quality],
        # per-scene media dir: parallel renders sharing one Tex cache hit Windows file locks
        "--media_dir", str(project.media_dir / stem), "--progress_bar", "none",
        "-o", stem, str(src), "MainScene",
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=env, cwd=project.dir, timeout=RENDER_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return False, f"render timed out after {RENDER_TIMEOUT_S}s (scene too long or an infinite updater?)"
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    tail = "\n".join(out.strip().splitlines()[-80:])
    if proc.returncode != 0:
        return False, tail
    videos = sorted(
        (project.media_dir / stem / "videos" / stem).rglob(f"{stem}.mp4"), key=lambda p: p.stat().st_mtime
    )
    videos = [v for v in videos if "partial_movie_files" not in v.parts]
    if not videos:
        return False, "manim exited 0 but no output video was found.\n" + tail
    shutil.copy2(videos[-1], project.renders_dir / f"{stem}.mp4")
    return True, tail


def render_scene(
    project: Project, sb: Storyboard, index: int, quality: str, state: State, say=print
) -> bool:
    """Render (with automatic error fixes), then check pacing and rework once if too static."""
    if not _render_with_fixes(project, sb, index, quality, state, say):
        return False
    try:
        _check_pacing(project, sb, index, quality, state, say)
    except UsageLimitError:
        raise
    except Exception as e:  # a pacing problem must never lose a good render
        _log(project.scenes_dir / f"{project.scene_stem(index)}.log", f"pacing check failed: {e!r}")
    return True


def _check_pacing(project: Project, sb: Storyboard, index: int, quality: str, state: State,
                  say=print) -> None:
    stem = project.scene_stem(index)
    src = project.scenes_dir / f"{stem}.py"
    mp4 = project.renders_dir / f"{stem}.mp4"
    caps = project.renders_dir / f"{stem}.captions.json"
    log = project.scenes_dir / f"{stem}.log"
    if state.scene(stem).get("pacing_checked") == file_hash(src):
        return  # this exact code was already checked (and reworked at most once)
    before = pacing.analyze(mp4)
    _log(log, "pacing: " + before.describe(pacing.load_captions(caps)))
    if not before.needs_rework() or not config.PACING_REWORK:
        flag = "ok" if not before.needs_rework() else "too static (rework disabled)"
        say(f"  {stem} pacing {flag}: {before.summary()}")
        state.update(stem, pacing_checked=file_hash(src), pacing=before.summary())
        return

    say(f"  [yellow]{stem} is too static ({before.summary()}) - asking Claude to make it more "
        f"dynamic[/]")
    old_code, old_render = src.read_text("utf-8"), dict(state.scene(stem).get("render") or {})
    backups = {p: p.with_suffix(p.suffix + ".bak") for p in (mp4, caps) if p.exists()}
    for p, b in backups.items():
        shutil.copy2(p, b)
    try:
        new_code = pace_scene(project, sb, index, old_code,
                              before.describe(pacing.load_captions(caps)))
    except UsageLimitError:
        raise
    except ClaudeError as e:
        _log(log, f"pacing rework failed: {e}")
        state.update(stem, pacing_checked=file_hash(src), pacing=before.summary())
        for b in backups.values():
            b.unlink(missing_ok=True)
        return
    src.write_text(new_code, encoding="utf-8")
    if _render_with_fixes(project, sb, index, quality, state, say, quiet=True):
        after = pacing.analyze(mp4)
        _log(log, "pacing after rework: " + after.describe(pacing.load_captions(caps)))
        if after.score() < before.score():
            say(f"  [green]{stem} reworked[/]: {before.summary()}  ->  {after.summary()}")
            state.update(stem, pacing_checked=file_hash(src), pacing=after.summary())
            for b in backups.values():
                b.unlink(missing_ok=True)
            return
        say(f"  {stem}: the rework was not more dynamic ({after.summary()}) - keeping the original")
    else:
        say(f"  {stem}: the reworked version did not render - keeping the original")
    src.write_text(old_code, encoding="utf-8")  # revert code, video and captions
    for p, b in backups.items():
        shutil.move(b, p)
    state.update(stem, code_hash=file_hash(src), render=old_render,
                 pacing_checked=file_hash(src), pacing=before.summary())


def _render_with_fixes(project: Project, sb: Storyboard, index: int, quality: str, state: State,
                       say=print, quiet: bool = False) -> bool:
    stem = project.scene_stem(index)
    src = project.scenes_dir / f"{stem}.py"
    log = project.scenes_dir / f"{stem}.log"
    for attempt in range(config.MAX_FIX_ATTEMPTS + 1):
        ok, tail = run_manim(project, stem, quality)
        _log(log, f"render attempt {attempt + 1} ({'ok' if ok else 'FAILED'})\n{tail}")
        if ok:
            state.update(stem, render={"code_hash": file_hash(src), "quality": quality, "status": "ok"})
            if not quiet:
                say(f"  [green]rendered[/] {stem}" + (f" (after {attempt} fix(es))" if attempt else ""))
            return True
        if attempt == config.MAX_FIX_ATTEMPTS:
            break
        say(f"  [yellow]{stem} failed to render - asking Claude to fix it "
            f"({attempt + 1}/{config.MAX_FIX_ATTEMPTS})[/]")
        try:
            fixed = fix_scene(project, sb, index, src.read_text("utf-8"), tail)
        except UsageLimitError:
            raise
        except ClaudeError as e:
            _log(log, f"fix attempt failed: {e}")
            continue
        src.write_text(fixed, encoding="utf-8")
        state.update(stem, code_hash=file_hash(src))
    state.update(stem, render={"code_hash": file_hash(src), "quality": quality, "status": "failed"})
    if quiet:
        return False
    say(f"  [red]{stem} still fails after {config.MAX_FIX_ATTEMPTS} fixes - skipped. "
        f"See {log}; edit the .py and run "
        f"`python -m pipeline resume {project.name} --from render --only {stem}`[/]")
    return False


def needs_render(project: Project, stem: str, quality: str, state: State) -> bool:
    src = project.scenes_dir / f"{stem}.py"
    r = state.scene(stem).get("render") or {}
    return not (
        r.get("status") == "ok"
        and r.get("quality") == quality
        and r.get("code_hash") == file_hash(src)
        and (project.renders_dir / f"{stem}.mp4").exists()
    )
