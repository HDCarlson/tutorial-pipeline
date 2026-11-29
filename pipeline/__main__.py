"""CLI:  python -m pipeline make | revise | approve | resume | status"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

from . import config
from . import usage as usage_mod
from .build import build as _build
from .config import Project
from .ingest import import_notes
from .llm import UsageLimitError
from .models import Storyboard
from .script_io import ScriptError, read_script, snapshot_version, write_script
from .state import State
from .storyboard import create_storyboard, parse_minutes, review_storyboard, revise_storyboard

for _stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252 (mangles x², →)
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

app = typer.Typer(
    add_completion=False,
    help="Lecture notes -> reviewed script -> Manim video. Run with no command to open the GUI.",
)
console = Console(highlight=False)
say = console.print


def _rel(p: Path) -> str:
    try:
        return str(p.relative_to(Path.cwd()))
    except ValueError:
        return str(p)


def _preflight(need_render: bool = False) -> None:
    from .llm import check_claude_cli

    if problem := check_claude_cli():
        say(f"[red]{problem}[/]")
        raise typer.Exit(1)
    if need_render and not config.has_ffmpeg():
        say(f"[red]{config.FFMPEG_HELP}[/]")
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
    total = round(sb.estimated_seconds())
    say(f"[bold]{sb.title}[/] - {len(sb.scenes)} scenes, ~{total // 60}m{total % 60:02d}s")
    for i, s in enumerate(sb.scenes, 1):
        say(f"  {i:>2}. {s.title}  [dim]({len(s.captions)} captions, "
            f"~{round(s.estimated_seconds(i == 1))}s)[/]")


def _report_usage(project: Project, since: int) -> None:
    """Print Claude usage of the step that just ran, and the project's running total."""
    step = usage_mod.summary(project.dir, since)
    if step.calls:
        say(f"[dim]Claude usage for this step: {step.long()}[/]")
        say(f"[dim]Total for {project.name} so far: {usage_mod.summary(project.dir).short()}[/]")


# ------------------------------------------------------------------------------ commands ----
@app.callback(invoke_without_command=True)
def main(ctx: typer.Context):
    """No command given -> open the GUI."""
    if ctx.invoked_subcommand is None:
        from .gui import run_gui

        run_gui()


@app.command()
def gui():
    """Open the graphical interface."""
    from .gui import run_gui

    run_gui()



@app.command()
def make(
    notes: Path = typer.Argument(..., help="Lecture notes (.pdf, .md or .txt)"),
    name: str = typer.Option(..., "--name", "-n", help="Project name (folder under output/)"),
    pages: str = typer.Option("", "--pages", "-p", help="PDF pages to use, e.g. \"1-3, 5, 8-\" (default: all)"),
    minutes: str = typer.Option("", "--minutes", "-m",
                                help="Target video length in minutes, e.g. 5-7 (default: Claude decides)"),
    force: bool = typer.Option(False, help="Overwrite an existing script.md"),
    review: bool = typer.Option(config.SCRIPT_REVIEW, "--review/--no-review",
                                help="Have a second Claude agent check the draft for clarity and flow"),
):
    """Read the notes and draft script.md. Stops for your review - nothing is rendered."""
    try:
        target = parse_minutes(minutes)
    except ValueError as e:
        raise typer.BadParameter(str(e))
    _preflight()
    project = Project(name)
    if project.script_md.exists() and not force:
        say(f"[red]{_rel(project.script_md)} already exists.[/] Use `revise`/`approve`, "
            "or --force to start over.")
        raise typer.Exit(1)
    if project.script_md.exists():  # --force: keep the old script as a backup
        say(f"Backed up the old script to {_rel(snapshot_version(project.script_md))}")
    try:
        dest = import_notes(notes, project, pages)
    except (ValueError, FileNotFoundError) as e:
        say(f"[red]{e}[/]")
        raise typer.Exit(1)
    say(f"Reading {dest.name} and drafting the script with Claude (this can take a few minutes)...")
    mark = usage_mod.marker(project.dir)
    try:
        sb = create_storyboard(project, target, say=say, review=review)
    except UsageLimitError as e:
        _limit_exit(e, project)
    finally:
        _report_usage(project, mark)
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
    mark = usage_mod.marker(project.dir)
    try:
        new = revise_storyboard(project, current, instructions)
    except UsageLimitError as e:
        _limit_exit(e, project)
    finally:
        _report_usage(project, mark)
    backup = snapshot_version(project.script_md)
    write_script(project.script_md, new, name)
    changed = sum(
        1 for i, s in enumerate(new.scenes)
        if i >= len(current.scenes) or s != current.scenes[i]
    )
    _scene_summary(new)
    say(f"\nUpdated {_rel(project.script_md)} ({changed} scene(s) changed; "
        f"{len(current.scenes)} -> {len(new.scenes)} scenes). Previous version: {_rel(backup)}")


@app.command("review")
def review_cmd(
    name: str = typer.Argument(..., help="Project name"),
    minutes: str = typer.Option("", "--minutes", "-m",
                                help="Keep the script within this length in minutes, e.g. 5-7"),
):
    """Have a second Claude agent check script.md for ease of understanding and flow, and fix it."""
    try:
        target = parse_minutes(minutes)
    except ValueError as e:
        raise typer.BadParameter(str(e))
    _preflight()
    project = _load_project(name)
    current = _read_script_or_exit(project)
    mark = usage_mod.marker(project.dir)
    try:
        new = review_storyboard(project, current, target, say=say)
    except UsageLimitError as e:
        _limit_exit(e, project)
    finally:
        _report_usage(project, mark)
    if new is current:
        return
    backup = snapshot_version(project.script_md)
    write_script(project.script_md, new, name)
    _scene_summary(new)
    say(f"\nUpdated {_rel(project.script_md)}. Previous version: {_rel(backup)}")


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
    mark = usage_mod.marker(project.dir)
    try:
        _build(project, sb, quality, regen=set(regen), say=say)
    except UsageLimitError as e:
        _limit_exit(e, project)
    finally:
        _report_usage(project, mark)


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
    mark = usage_mod.marker(project.dir)
    try:
        _build(project, sb, quality, only=set(only) or None, skip_codegen=True,
              skip_render=(from_ == "assemble"), say=say)
    except UsageLimitError as e:
        _limit_exit(e, project)
    finally:
        _report_usage(project, mark)


@app.command()
def batch(
    items: list[str] = typer.Argument(
        None, help="Notes files to add to the queue. Use file.pdf@1-5 for a page range."),
    split: int = typer.Option(0, "--split", help="Split each PDF into videos of N pages each"),
    draft_only: bool = typer.Option(False, "--draft-only", help="Only draft scripts (review first)"),
    parallel: int = typer.Option(5, "--parallel", "-j", min=1, max=5, help="Videos at once (1-5)"),
    quality: str = typer.Option("m", "--quality", "-q", help="l | m | h | k"),
    list_only: bool = typer.Option(False, "--list", help="Show the queue and exit"),
    clear_finished: bool = typer.Option(False, "--clear-finished", help="Remove finished jobs from the queue"),
    minutes: str = typer.Option("", "--minutes", "-m",
                                help="Target length of each added video in minutes, e.g. 5-7"),
    instructions: str = typer.Option("", "--instructions",
                                     help="Extra requirements for the added videos' scripts, e.g. "
                                          "a required structure"),
    names: list[str] = typer.Option([], "--name",
                                    help="Folder name for each added item, in order (repeat per item)"),
    review: bool = typer.Option(config.SCRIPT_REVIEW, "--review/--no-review",
                                help="Have a second Claude agent check each draft for clarity and flow"),
):
    """Make several videos in parallel (up to 5 at once) until done or the Claude usage limit.

    Added items join the saved queue (output/batch_queue.json); every unfinished job in the
    queue then runs. Run `batch` again with no items to continue after a usage limit.
    """
    from .batch import (FINISHED, BatchRunner, load_queue, make_job, parse_cli_item,
                        save_queue, split_specs)
    from .ingest import pdf_page_count

    if quality not in config.QUALITY_FLAGS:
        raise typer.BadParameter(f"quality must be one of {list(config.QUALITY_FLAGS)}")
    try:
        parse_minutes(minutes)
    except ValueError as e:
        raise typer.BadParameter(str(e))
    jobs = load_queue()
    if clear_finished:
        jobs = [j for j in jobs if j.status not in FINISHED]
        save_queue(jobs)
    taken = {j.name for j in jobs}
    if names and (split or len(names) != len(items or [])):
        raise typer.BadParameter("--name must be given once per item (and not with --split)")
    for n_item, item in enumerate(items or []):
        path, pages = parse_cli_item(item)
        try:
            if split and not pages and path.suffix.lower() == ".pdf":
                new = [make_job(path, spec, taken) for spec in split_specs(pdf_page_count(path), split)]
            else:
                new = [make_job(path, pages, taken)]
        except (ValueError, FileNotFoundError) as e:
            say(f"[red]{e}[/]")
            raise typer.Exit(1)
        for j in new:
            j.minutes = minutes.strip()
            j.instructions = instructions.strip()
        if names:
            wanted = names[n_item].strip().replace("/", "-").replace("\\", "-")
            if not wanted or wanted in taken - {new[0].name} or (config.OUTPUT_DIR / wanted).exists():
                say(f"[red]Name {wanted!r} is empty or already used.[/]")
                raise typer.Exit(1)
            taken.discard(new[0].name)
            taken.add(wanted)
            new[0].name = wanted
        jobs += new
        for j in new:
            length = f", {j.minutes} min" if j.minutes else ""
            say(f"  queued [bold]{j.name}[/]  ({path.name}, pages {j.label_pages()}{length})")
    save_queue(jobs)
    if list_only or not jobs:
        if not jobs:
            say("The queue is empty. Add files: python -m pipeline batch a.pdf b.pdf lecture.pdf@1-5")
        for j in jobs:
            used = usage_mod.summary(j.project.dir).short()
            say(f"  {j.name:<30} {Path(j.source).name:<24} pages {j.label_pages():<9} "
                f"{used:>14}  {j.status}" + (f"  ({j.message})" if j.message else ""))
        return
    _preflight(need_render=not draft_only)
    runner = BatchRunner(jobs, build_videos=not draft_only, parallel=parallel, quality=quality, say=say,
                         review=review, on_update=lambda j: say(f"[dim]-> {j.name}: {j.status}[/]"))
    runner.run()
    if runner.limit_hit:
        raise typer.Exit(2)


@app.command()
def thumbnail(names: list[str] = typer.Argument(
        None, help="Project name(s); omit for every video in the output folder")):
    """(Re)make thumbnail.png for videos from their approved scripts (no Claude usage)."""
    from .thumbnail import make_thumbnail

    if names:
        projects = [_load_project(n) for n in names]
    else:
        projects = [Project(d.name) for d in sorted(config.OUTPUT_DIR.iterdir())
                    if d.is_dir() and (d / "storyboard.json").exists()] if config.OUTPUT_DIR.exists() else []
    if not projects:
        say("No approved videos found.")
        raise typer.Exit(1)
    for project in projects:
        sb = Storyboard.model_validate_json(project.storyboard_json.read_text("utf-8"))
        ok, msg = make_thumbnail(project, sb)
        say(f"  {project.name}: " + (_rel(project.dir / "thumbnail.png") if ok
                                     else f"[red]failed[/] {msg[-300:]}"))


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
    say(f"Claude usage: {usage_mod.summary(project.dir).long()}")


@app.command("usage")
def usage_cmd(name: Optional[str] = typer.Argument(None, help="Project name (omit for all projects)")):
    """Show how much Claude usage videos took (tokens per step, per video, and in total)."""
    if name:
        project = _load_project(name)
        stages = usage_mod.by_stage(project.dir)
        if not stages:
            say("No Claude usage recorded for this project (projects made before usage tracking "
                "was added have none).")
            return
        say(f"[bold]{name}[/]")
        labels = {"draft": "draft script", "review": "script review", "revise": "revisions", "codegen": "scene code",
                  "fix": "render fixes", "pacing": "pacing rework"}
        for stage, u in stages.items():
            say(f"  {labels.get(stage, stage):<13} {u.calls:>3} call(s)  {u.short():>14}  "
                f"~${u.cost_usd:.2f}")
        say(f"  {'total':<13} {usage_mod.summary(project.dir).long()}")
        return
    rows = []
    for d in sorted(p for p in config.OUTPUT_DIR.iterdir() if p.is_dir()) if config.OUTPUT_DIR.exists() else []:
        u = usage_mod.summary(d)
        if u.calls:
            rows.append((d.name, u, (d / "final.mp4").exists()))
    if not rows:
        say("No Claude usage recorded yet.")
        return
    total = usage_mod.Usage()
    say(f"  {'video':<32} {'calls':>5} {'tokens':>14} {'API value':>10}  finished")
    for n, u, done in rows:
        total = total + u
        say(f"  {n:<32} {u.calls:>5} {u.short():>14} {'~$' + format(u.cost_usd, '.2f'):>10}  "
            f"{'yes' if done else 'no'}")
    say(f"  {'TOTAL':<32} {total.calls:>5} {total.short():>14} {'~$' + format(total.cost_usd, '.2f'):>10}")
    finished = [u for _, u, done in rows if done]
    if finished:
        avg = sum((u.total_tokens for u in finished), 0) // len(finished)
        say("")
        say(f"Average per finished video: {usage_mod.fmt_tokens(avg)} tokens. Compare with "
            "/usage in Claude Code to see what share of your plan's limit one video takes.")
    say("[dim]API value = what these tokens would cost at API list prices; on a subscription you "
        "are not billed this - it just makes videos comparable.[/]")


if __name__ == "__main__":
    app()
