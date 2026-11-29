"""Stage 1: notes -> Storyboard, and `revise` (Claude edits the script on request)."""

from __future__ import annotations

import re
from typing import Callable

from . import config
from .config import Project
from .llm import ClaudeError, UsageLimitError, ask_model, load_prompt
from .models import ScriptReview, Storyboard

READ_TURNS = 30           # long PDFs are read in page chunks, each a tool turn
SECONDS_PER_BEAT = 5.0    # typical caption beat: ~12 words read at 3 words/s + swap animation
LENGTH_TOLERANCE = 0.03   # accept scripts within 3% outside the requested range
MAX_LENGTH_FIXES = 2      # automatic "make it longer/shorter" revisions after drafting


def parse_minutes(text: str | None) -> tuple[float, float] | None:
    """'5-7' -> (5, 7); '6' -> (5.5, 6.5); '' / None -> None (let Claude decide)."""
    text = (text or "").strip().lower().replace("min", "").replace("utes", "").strip()
    if not text:
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:-|to|–)\s*(\d+(?:\.\d+)?)", text)
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
    elif re.fullmatch(r"\d+(?:\.\d+)?", text):
        lo, hi = float(text) - 0.5, float(text) + 0.5
    else:
        raise ValueError(f"Can't read the length {text!r}. Use minutes like 5-7 or 6.")
    if not 0.5 <= lo <= hi <= 60:
        raise ValueError(f"Length {text!r} must be a range between 0.5 and 60 minutes.")
    return lo, hi


def _length_hint(minutes: tuple[float, float]) -> str:
    lo, hi = minutes
    b_lo, b_hi = round(lo * 60 / SECONDS_PER_BEAT), round(hi * 60 / SECONDS_PER_BEAT)
    return (
        f"\n\nTARGET LENGTH: the finished video must run {lo:g}-{hi:g} minutes. Its length comes "
        f"almost entirely from the captions (read at about 3 words per second; one beat of a "
        f"~12-word caption is about {SECONDS_PER_BEAT:g} seconds), so plan roughly {b_lo}-{b_hi} "
        "caption beats in total, spread over as many scenes as the material needs (one idea per "
        "scene, 3-8 beats each). This overrides the usual 4-10 scene guideline. Earn the time with "
        "depth - intuition first, worked examples with real numbers, visual checks of results, "
        "connections between ideas - never with filler or repetition."
    )


def create_storyboard(project: Project, minutes: tuple[float, float] | None = None,
                      say: Callable[[str], None] = print, instructions: str = "",
                      review: bool | None = None) -> Storyboard:
    """Draft the script, fit it to the target length, then (by default) have a second Claude
    agent review it for ease of understanding and flow. `review=None` uses config.SCRIPT_REVIEW."""
    sb = _draft(project, minutes, say, instructions)
    if config.SCRIPT_REVIEW if review is None else review:
        sb = review_storyboard(project, sb, minutes, say, instructions)
    return sb


def _draft(project: Project, minutes: tuple[float, float] | None,
           say: Callable[[str], None], instructions: str) -> Storyboard:
    notes = project.notes
    assert notes is not None, "no notes imported"
    prompt = (
        f"The lecture notes are in the file `{notes.name}` in the current directory. "
        "Read ALL of it with the Read tool (for long PDFs, read it page range by page range "
        "until you have seen every page), then write the storyboard for the explainer video "
        "as JSON matching the required schema."
    )
    if minutes:
        prompt += _length_hint(minutes)
    if instructions.strip():
        prompt += ("\n\nREQUIRED BY THE USER (follow exactly; it overrides the general guidelines "
                   f"where they differ):\n{instructions.strip()}")
    sb = ask_model(
        prompt, Storyboard, system=load_prompt("storyboard_system.md"), cwd=project.dir,
        tools=["Read"], max_turns=READ_TURNS, stage="draft",
    )
    return fit_length(project, sb, minutes, say, instructions) if minutes else sb


def fit_length(project: Project, sb: Storyboard, minutes: tuple[float, float],
               say: Callable[[str], None] = print, instructions: str = "") -> Storyboard:
    """Revise the script (at most MAX_LENGTH_FIXES times) until its estimated length fits."""
    lo, hi = minutes
    for attempt in range(MAX_LENGTH_FIXES + 1):
        est = sb.estimated_seconds() / 60
        if lo * (1 - LENGTH_TOLERANCE) <= est <= hi * (1 + LENGTH_TOLERANCE):
            say(f"Script length ~{est:.1f} min (target {lo:g}-{hi:g} min).")
            return sb
        if attempt == MAX_LENGTH_FIXES:
            say(f"Script is still ~{est:.1f} min after {MAX_LENGTH_FIXES} adjustments "
                f"(target {lo:g}-{hi:g} min) - keeping it; adjust script.md by hand if needed.")
            return sb
        longer = est < lo
        say(f"Script is ~{est:.1f} min; target {lo:g}-{hi:g} min - asking Claude to make it "
            f"{'longer' if longer else 'shorter'}...")
        how = (
            "Add depth from the notes: more caption beats and, where useful, extra scenes - "
            "intuition before formulas, worked examples with actual numbers, visual checks of "
            "results, links between ideas. No filler or repetition."
            if longer else
            "Cut the least essential beats, tighten wording and merge scenes where natural, "
            "keeping every key idea from the notes."
        )
        sb = revise_storyboard(project, sb, (
            f"The script currently runs about {est:.1f} minutes (estimated from caption reading "
            f"time at 3 words/s); it must run {lo:g}-{hi:g} minutes, ideally about "
            f"{(lo + hi) / 2:.1f}. Make it {'longer' if longer else 'shorter'}: {how} "
            f"That means about {round(((lo + hi) / 2 * 60) / SECONDS_PER_BEAT)} caption beats in "
            "total. Keep the style rules (short captions, dynamic visual cues)."
            + (f" Keep following the user's required structure:\n{instructions.strip()}"
               if instructions.strip() else "")
        ))
    return sb


REVIEW_NOTES = "review.md"        # what the reviewer found and changed
DRAFT_BEFORE_REVIEW = "script.draft.md"  # the script as it was before the review


def review_storyboard(project: Project, sb: Storyboard,
                      minutes: tuple[float, float] | None = None,
                      say: Callable[[str], None] = print, instructions: str = "") -> Storyboard:
    """Second opinion: a separate Claude call, with an editor's brief instead of the writer's,
    checks the script for ease of understanding and flow and returns a corrected version.

    The pre-review script is kept as script.draft.md and the findings go to review.md. If the
    review fails (other than by the usage limit), the unreviewed draft is used.
    """
    from .script_io import write_script

    say("A second Claude agent is reviewing the script for clarity and flow...")
    notes = project.notes
    prompt = (
        (f"The lecture notes the script is based on are in `{notes.name}` in the current "
         "directory; read them with the Read tool to check facts, notation and examples.\n\n"
         if notes else "")
        + "Review this storyboard, drafted by another writer, for ease of understanding and flow, "
        f"and return your findings plus the improved storyboard. It has {sb.beat_count()} caption "
        f"beats and runs about {sb.estimated_seconds() / 60:.1f} minutes; keep it that long.\n\n"
        f"```json\n{sb.model_dump_json(indent=1)}\n```"
        + (f"\n\nThe user's required instructions for this script (it must still follow them):\n"
           f"{instructions.strip()}" if instructions.strip() else "")
    )
    system = (load_prompt("script_review_system.md")
              + "\n\n# The writer's guidelines (the script must still follow them)\n\n"
              + load_prompt("storyboard_system.md"))
    try:
        result = ask_model(prompt, ScriptReview, system=system, cwd=project.dir,
                           tools=["Read"] if notes else [], max_turns=READ_TURNS, stage="review")
    except UsageLimitError:
        raise
    except ClaudeError as e:
        say(f"Script review failed ({e}) - keeping the unreviewed draft.")
        return sb

    write_script(project.dir / DRAFT_BEFORE_REVIEW, sb, project.name)
    lines = [f"# Script review: {project.name}", "",
             f"The script before this review is saved as `{DRAFT_BEFORE_REVIEW}`.", ""]
    lines += [f"- {i}" for i in result.issues] or ["No problems found; the script was kept as is."]
    (project.dir / REVIEW_NOTES).write_text("\n".join(lines) + "\n", encoding="utf-8")
    if result.issues:
        say(f"Review: {len(result.issues)} fix(es) to clarity/flow - see {REVIEW_NOTES}:")
        for issue in result.issues[:8]:
            say(f"  - {issue}")
        if len(result.issues) > 8:
            say(f"  ... and {len(result.issues) - 8} more")
    else:
        say("Review: the script is clear and flows well - no changes.")
    new = result.storyboard
    return fit_length(project, new, minutes, say, instructions) if minutes else new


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
