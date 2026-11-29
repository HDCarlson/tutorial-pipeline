"""Stage 1: notes -> Storyboard, and `revise` (Claude edits the script on request)."""

from __future__ import annotations

from .config import Project
from .llm import ask_model, load_prompt
from .models import Storyboard

READ_TURNS = 30  # long PDFs are read in page chunks, each a tool turn


def create_storyboard(project: Project) -> Storyboard:
    notes = project.notes
    assert notes is not None, "no notes imported"
    prompt = (
        f"The lecture notes are in the file `{notes.name}` in the current directory. "
        "Read ALL of it with the Read tool (for long PDFs, read it page range by page range "
        "until you have seen every page), then write the storyboard for the explainer video "
        "as JSON matching the required schema."
    )
    return ask_model(
        prompt, Storyboard, system=load_prompt("storyboard_system.md"), cwd=project.dir,
        tools=["Read"], max_turns=READ_TURNS, stage="draft",
    )


def revise_storyboard(project: Project, current: Storyboard, instructions: str) -> Storyboard:
    notes = project.notes
    notes_hint = (
        f"The original lecture notes are in `{notes.name}` in the current directory; read them "
        "with the Read tool only if the change needs material from them.\n\n"
        if notes else ""
    )
    prompt = (
        f"{notes_hint}Here is the current storyboard (JSON). The user may have hand-edited it - "
        "keep everything they did not ask to change exactly as it is.\n\n"
        f"```json\n{current.model_dump_json(indent=1)}\n```\n\n"
        f"Apply this change request from the user:\n\n{instructions}\n\n"
        "Return the full updated storyboard as JSON matching the required schema."
    )
    return ask_model(
        prompt, Storyboard, system=load_prompt("storyboard_system.md"), cwd=project.dir,
        tools=["Read"] if notes else [], max_turns=READ_TURNS, stage="revise",
    )
