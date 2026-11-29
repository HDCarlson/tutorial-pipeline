"""CLI:  python -m pipeline make | revise | approve | resume | status"""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

from . import config
from .assemble import assemble
from .codegen import generate_scene
from .config import Project
from .ingest import import_notes
from .llm import ClaudeError, UsageLimitError
from .models import Storyboard
from .render import needs_render, render_scene
from .script_io import ScriptError, read_script, snapshot_version, write_script
from .state import State, file_hash
from .storyboard import create_storyboard, revise_storyboard

for _stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252 (mangles x², →)
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

app = typer.Typer(add_completion=False, help="Lecture notes -> reviewed script -> Manim video.")
console = Console(highlight=False)
say = console.print


def _rel(p: Path) -> str:
    try:
        return str(p.relative_to(Path.cwd()))
    except ValueError:
        return str(p)


def _preflight(need_render: bool = False) -> None:
    if not config.find_claude():
        say("[red]Claude Code CLI not found.[/] Install it and log in with your subscription, "
            "or set CLAUDE_BIN to the claude executable.")
        raise typer.Exit(1)
    if need_render and not config.has_latex():
        say("[yellow]LaTeX (latex + dvisvgm) not found - scenes will be generated without "
            "MathTex. Install MiKTeX for proper equations.[/]")


def _load_project(name: str) -> Project:
    project = Project(name)
    if not project.dir.exists():
        say(f"[red]No project named {name!r}[/] (looked in {_rel(project.dir)})")
        raise typer.Exit(1)
    return project


def _read_script_or_exit(project: Project) -> Storyboard:
    try:
        return read_script(project.script_md)
    except FileNotFoundError:
        say(f"[red]{_rel(project.script_md)} not found.[/] Run `make` first.")
        raise typer.Exit(1)
    except ScriptError as e:
        say(f"[red]{_rel(project.script_md)} has problems - fix them and try again:[/]")
        for err in e.errors:
            say(f"  - {err}")
        raise typer.Exit(1)


def _limit_exit(e: UsageLimitError, project: Project) -> None:
    say(f"[red]{e}[/]\nProgress is saved. When your limit resets, re-run the same command "
        f"(already-finished scenes are skipped).")
    raise typer.Exit(2)


def _scene_summary(sb: Storyboard) -> None:
    total = sum(s.est_seconds for s in sb.scenes)
    say(f"[bold]{sb.title}[/] - {len(sb.scenes)} scenes, ~{total // 60}m{total % 60:02d}s")
    for i, s in enumerate(sb.scenes, 1):
        say(f"  {i:>2}. {s.title}  [dim]({len(s.captions)} captions, ~{s.est_seconds}s)[/]")


# --------------------------------------------------------------------------------- build ----
def build(project: Project, sb: Storyboard, quality: str, *, regen: set[str] = frozenset(),
          only: set[str] | None = None, skip_codegen: bool = False, skip_render: bool = False) -> None:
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
        with ThreadPoolExecutor(config.CODEGEN_WORKERS) as pool:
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
        with ThreadPoolExecutor(config.RENDER_WORKERS) as pool:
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


# ------------------------------------------------------------------------------ commands ----
@app.command()
def make(
    notes: Path = typer.Argument(..., help="Lecture notes (.pdf, .md or .txt)"),
    name: str = typer.Option(..., "--name", "-n", help="Project name (folder under output/)"),
    force: bool = typer.Option(False, help="Overwrite an existing script.md"),
):
    """Read the notes and draft script.md. Stops for your review - nothing is rendered."""
    _preflight()
    project = Project(name)
    if project.script_md.exists() and not force:
        say(f"[red]{_rel(project.script_md)} already exists.[/] Use `revise`/`approve`, "
            "or --force to start over.")
        raise typer.Exit(1)
    dest = import_notes(notes, project)
    say(f"Reading {dest.name} and drafting the script with Claude (this can take a few minutes)...")
    try:
        sb = create_storyboard(project)
    except UsageLimitError as e:
        _limit_exit(e, project)
    write_script(project.script_md, sb, name)
    _scene_summary(sb)
    say(f"\n[bold]Review and edit:[/] {_rel(project.script_md)}")
    say(f"  ask for changes:  python -m pipeline revise {name} \"make scene 2 more concrete\"")
    say(f"  build the video:  python -m pipeline approve {name}")


@app.command()
def revise(
    name: str = typer.Argument(..., help="Project name"),
    instructions: str = typer.Argument(..., help="What to change, in plain English"),
):
    """Have Claude rewrite script.md per your instructions (your hand edits are kept)."""
    _preflight()
    project = _load_project(name)
    current = _read_script_or_exit(project)
    say("Revising the script with Claude...")
    try:
        new = revise_storyboard(project, current, instructions)
    except UsageLimitError as e:
        _limit_exit(e, project)
    backup = snapshot_version(project.script_md)
    write_script(project.script_md, new, name)
    changed = sum(
        1 for i, s in enumerate(new.scenes)
        if i >= len(current.scenes) or s != current.scenes[i]
    )
    _scene_summary(new)
    say(f"\nUpdated {_rel(project.script_md)} ({changed} scene(s) changed; "
        f"{len(current.scenes)} -> {len(new.scenes)} scenes). Previous version: {_rel(backup)}")


@app.command()
def approve(
    name: str = typer.Argument(..., help="Project name"),
    quality: str = typer.Option("m", "--quality", "-q", help="l=480p15, m=720p30, h=1080p60, k=4K"),
    regen: list[str] = typer.Option([], help="Force regenerating code for a scene, e.g. --regen scene_03"),
):
    """Freeze script.md and build/rebuild the video (only changed scenes are redone)."""
    if quality not in config.QUALITY_FLAGS:
        raise typer.BadParameter(f"quality must be one of {list(config.QUALITY_FLAGS)}")
    _preflight(need_render=True)
    project = _load_project(name)
    sb = _read_script_or_exit(project)
    project.storyboard_json.write_text(sb.model_dump_json(indent=1), encoding="utf-8")
    _scene_summary(sb)
    try:
        build(project, sb, quality, regen=set(regen))
    except UsageLimitError as e:
        _limit_exit(e, project)


@app.command()
def resume(
    name: str = typer.Argument(..., help="Project name"),
    from_: str = typer.Option("render", "--from", help="render | assemble"),
    only: list[str] = typer.Option([], help="Only this scene (repeatable), e.g. --only scene_03"),
    quality: str = typer.Option("m", "--quality", "-q"),
):
    """Re-run rendering/assembly of the last APPROVED script (e.g. after hand-editing a scene .py)."""
    _preflight(need_render=True)
    project = _load_project(name)
    if not project.storyboard_json.exists():
        say("[red]Nothing approved yet.[/] Run `approve` first.")
        raise typer.Exit(1)
    sb = Storyboard.model_validate_json(project.storyboard_json.read_text("utf-8"))
    if from_ not in ("render", "assemble"):
        raise typer.BadParameter("--from must be 'render' or 'assemble'")
    try:
        build(project, sb, quality, only=set(only) or None, skip_codegen=True,
              skip_render=(from_ == "assemble"))
    except UsageLimitError as e:
        _limit_exit(e, project)


@app.command()
def status(name: str = typer.Argument(..., help="Project name")):
    """Show each scene's code/render state."""
    project = _load_project(name)
    state = State(project)
    if not project.storyboard_json.exists():
        say("Not approved yet - script.md is waiting for review.")
        return
    sb = Storyboard.model_validate_json(project.storyboard_json.read_text("utf-8"))
    for i, s in enumerate(sb.scenes):
        stem = project.scene_stem(i)
        st = state.scene(stem)
        code = "code ok" if st.get("spec_hash") == s.spec_hash() else "code stale"
        r = (st.get("render") or {}).get("status", "not rendered")
        say(f"  {stem}  {code:<10}  {r:<12}  {s.title}")
    if project.final_mp4.exists():
        say(f"Final video: {_rel(project.final_mp4)}")


if __name__ == "__main__":
    app()
