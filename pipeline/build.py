"""Stages 2-4 for an approved storyboard: codegen -> render -> assemble (only what changed)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

from . import config
from .assemble import assemble
from .codegen import generate_scene
from .config import Project
from .llm import ClaudeError, UsageLimitError
from .models import Storyboard
from .render import needs_render, render_scene
from .state import State, file_hash


def _rel(p: Path) -> str:
    try:
        return str(p.relative_to(config.ROOT))
    except ValueError:
        return str(p)


# --------------------------------------------------------------------------------- build ----
def build(project: Project, sb: Storyboard, quality: str, *, regen: set[str] = frozenset(),
          only: set[str] | None = None, skip_codegen: bool = False, skip_render: bool = False,
          say: Callable[[str], None] = print, codegen_workers: int | None = None,
          render_workers: int | None = None) -> list[str]:
    """Returns the scene stems missing from the final video (empty list = complete)."""
    state = State(project)
    stems = [project.scene_stem(i) for i in range(len(sb.scenes))]
    project.scenes_dir.mkdir(parents=True, exist_ok=True)

    # scenes removed from the script: forget them and delete their generated files
    for stale in state.drop_except(set(stems)):
        for p in (project.scenes_dir / f"{stale}.py", project.renders_dir / f"{stale}.mp4",
                  project.renders_dir / f"{stale}.captions.json"):
            p.unlink(missing_ok=True)

    # ---- stage 2: codegen (only scenes whose spec changed) ----
    if not skip_codegen:
        todo = [
            i for i, stem in enumerate(stems)
            if (only is None or stem in only) and (
                stem in regen
                or not (project.scenes_dir / f"{stem}.py").exists()
                or state.scene(stem).get("spec_hash") != sb.scenes[i].spec_hash()
            )
        ]
        if todo:
            say(f"[bold]Writing Manim code[/] for {len(todo)} scene(s) via Claude...")
        else:
            say("Scene code is up to date (no script changes).")
        with ThreadPoolExecutor(codegen_workers or config.CODEGEN_WORKERS) as pool:
            futs = {pool.submit(generate_scene, project, sb, i): i for i in todo}
            try:
                for fut in as_completed(futs):
                    i = futs[fut]
                    stem = stems[i]
                    try:
                        code = fut.result()
                    except UsageLimitError:
                        raise
                    except ClaudeError as e:
                        say(f"  [red]{stem}: code generation failed: {e}[/]")
                        continue
                    src = project.scenes_dir / f"{stem}.py"
                    src.write_text(code, encoding="utf-8")
                    state.update(stem, spec_hash=sb.scenes[i].spec_hash(), code_hash=file_hash(src),
                                 render=None)
                    say(f"  [green]wrote[/] {_rel(src)}")
            except UsageLimitError:
                pool.shutdown(cancel_futures=True)
                raise

    # ---- stage 3: render (only scenes whose code or quality changed) ----
    if not skip_render:
        todo = [
            i for i, stem in enumerate(stems)
            if (project.scenes_dir / f"{stem}.py").exists()
            and ((only is not None and stem in only)
                 or (only is None and needs_render(project, stem, quality, state)))
        ]
        if todo:
            say(f"[bold]Rendering[/] {len(todo)} scene(s) at quality '{quality}'...")
        with ThreadPoolExecutor(render_workers or config.RENDER_WORKERS) as pool:
            futs = [pool.submit(render_scene, project, sb, i, quality, state, say) for i in todo]
            try:
                for fut in as_completed(futs):
                    fut.result()
            except UsageLimitError:
                pool.shutdown(cancel_futures=True)
                raise

    # ---- stage 4: assemble ----
    say("[bold]Assembling[/] final video...")
    final, missing = assemble(project, len(sb.scenes))
    if missing:
        say(f"[yellow]Missing scenes (not in the video): {', '.join(missing)}[/]")
    say(f"[bold green]Done:[/] {_rel(final)}  (+ {_rel(project.final_srt)})")

    # ---- stage 5: thumbnail (local Manim render, no Claude call; never fails the build) ----
    from .thumbnail import make_thumbnail

    ok, msg = make_thumbnail(project, sb)
    say(f"Thumbnail: {_rel(project.dir / 'thumbnail.png')}" if ok
        else f"[yellow]Thumbnail failed (the video is fine):[/] {msg[-300:]}")
    return missing
