"""Batch mode: many videos (jobs) built in parallel until done or the Claude usage limit is reached.

A job is one video: a notes file, optionally restricted to some PDF pages. The queue is saved to
output/batch_queue.json, so a batch stopped by the subscription limit can simply be run again later:
finished jobs are skipped and half-built ones continue where they stopped (scripts already drafted
are reused, finished scenes aren't regenerated or re-rendered).
"""

from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from rich.markup import escape

from . import config
from . import usage as usage_mod
from .build import build
from .config import Project
from .ingest import SUPPORTED, parse_pages, pdf_page_count
from .llm import UsageLimitError
from .script_io import ScriptError, read_script, write_script
from .storyboard import create_storyboard, parse_minutes

MAX_PARALLEL = 5

# job statuses
QUEUED, DRAFTING, DRAFTED, BUILDING, DONE, PARTIAL, FAILED, PAUSED = (
    "queued", "drafting script", "script ready", "building video", "done", "done (some scenes missing)",
    "failed", "paused: usage limit",
)
FINISHED = {DONE, PARTIAL}


def queue_file() -> Path:
    return config.OUTPUT_DIR / "batch_queue.json"


@dataclass
class Job:
    name: str             # project folder under output/
    source: str           # absolute path of the notes file
    pages: str = ""       # PDF page selection like "1-5, 8"; "" = whole file
    minutes: str = ""     # target video length like "5-7"; "" = Claude decides
    instructions: str = ""  # extra requirements for the script (structure, focus, ...)
    status: str = QUEUED
    message: str = ""

    @property
    def project(self) -> Project:
        return Project(self.name)

    def label_pages(self) -> str:
        return self.pages or "all"


# ------------------------------------------------------------------------------ queue file ---
_save_lock = threading.Lock()


def load_queue() -> list[Job]:
    try:
        data = json.loads(queue_file().read_text("utf-8"))
        return [Job(**j) for j in data]
    except (FileNotFoundError, json.JSONDecodeError, TypeError):
        return []


def save_queue(jobs: list[Job]) -> None:
    with _save_lock:
        queue_file().parent.mkdir(parents=True, exist_ok=True)
        queue_file().write_text(json.dumps([asdict(j) for j in jobs], indent=1), encoding="utf-8")


# ---------------------------------------------------------------------------- making jobs ---
def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "video"


def unique_name(base: str, taken: set[str]) -> str:
    """Avoid clashing with other queued jobs and with existing project folders not in the queue."""
    name, n = base, 2
    while name in taken or (config.OUTPUT_DIR / name).exists():
        name, n = f"{base}-{n}", n + 1
    taken.add(name)
    return name


def make_job(path: Path, pages: str, taken: set[str]) -> Job:
    """Validate and create one job. Raises ValueError for unsupported files / bad page ranges."""
    path = path.expanduser().resolve()
    if not path.is_file():
        raise ValueError(f"File not found: {path}")
    if path.suffix.lower() not in SUPPORTED:
        raise ValueError(f"{path.name}: unsupported type (use PDF, Markdown or text)")
    pages = (pages or "").strip()
    if pages.lower() in ("all", "*"):
        pages = ""
    base = slug(path.stem)
    if pages:
        if path.suffix.lower() != ".pdf":
            raise ValueError(f"{path.name}: page selection only works for PDFs")
        parse_pages(pages, pdf_page_count(path))  # validate now, not mid-batch
        base = f"{base}-p{re.sub(r'[^0-9]+', '_', pages).strip('_').replace('_', '-')}"
    return Job(name=unique_name(base[:48], taken), source=str(path), pages=pages)


def split_specs(n_pages: int, chunk: int) -> list[str]:
    """split_specs(12, 5) -> ['1-5', '6-10', '11-12']"""
    if chunk < 1:
        raise ValueError("Chunk size must be at least 1 page.")
    return [f"{a}-{min(a + chunk - 1, n_pages)}" if min(a + chunk - 1, n_pages) > a else str(a)
            for a in range(1, n_pages + 1, chunk)]


def parse_cli_item(item: str) -> tuple[Path, str]:
    """'notes.pdf@1-5' -> (notes.pdf, '1-5'); plain paths (incl. 'C:\\x.pdf') -> (path, '')."""
    head, sep, tail = item.rpartition("@")
    if sep and re.fullmatch(r"[\d\s,;\-]+", tail):
        return Path(head), tail
    return Path(item), ""


# --------------------------------------------------------------------------------- runner ---
class BatchRunner:
    """Runs jobs `parallel` at a time. Stops starting new jobs once the usage limit is hit."""

    def __init__(self, jobs: list[Job], *, build_videos: bool, parallel: int, quality: str,
                 say: Callable[[str], None] = print,
                 on_update: Callable[[Job], None] | None = None, review: bool | None = None):
        self.jobs = jobs
        self.review = review  # second-agent script review; None = config.SCRIPT_REVIEW
        self.build_videos = build_videos
        self.parallel = max(1, min(MAX_PARALLEL, parallel))
        self.quality = quality
        self.say = say
        self.on_update = on_update or (lambda job: None)
        self.stop_event = threading.Event()
        self.limit_hit = False
        self.run_usage = usage_mod.Usage()  # Claude usage of this run, all jobs
        self._usage_lock = threading.Lock()

    def stop(self) -> None:
        """Don't start any more jobs; running ones finish."""
        self.stop_event.set()

    def pending(self) -> list[Job]:
        skip = FINISHED if self.build_videos else FINISHED | {DRAFTED}
        return [j for j in self.jobs if j.status not in skip]

    def run(self) -> dict[str, int]:
        todo = self.pending()
        mode = "drafting + building" if self.build_videos else "drafting scripts for"
        self.say(f"Batch: {mode} {len(todo)} video(s), up to {self.parallel} at a time.")
        with ThreadPoolExecutor(self.parallel) as pool:
            list(pool.map(self._run_job, todo))
        counts: dict[str, int] = {}
        for j in self.jobs:
            counts[j.status] = counts.get(j.status, 0) + 1
        summary = ", ".join(f"{n} {s}" for s, n in counts.items())
        self.say(f"Batch finished: {summary}.")
        if self.run_usage.calls:
            self.say(f"Claude usage of this batch run: {self.run_usage.long()}")
        if self.limit_hit:
            self.say("Claude usage limit reached - unfinished videos are paused. Run the queue again "
                     "after your limit resets; finished work is kept and skipped.")
        return counts

    def _set(self, job: Job, status: str, message: str = "") -> None:
        job.status, job.message = status, message
        save_queue(self.jobs)
        self.on_update(job)

    def _run_job(self, job: Job) -> None:
        if self.stop_event.is_set():
            if self.limit_hit:
                self._set(job, PAUSED, "not started - usage limit")
            return
        tag = escape(f"[{job.name}]")  # literal brackets, not a rich style tag
        log = lambda m: self.say(f"{tag} {m}")  # noqa: E731
        project = job.project
        mark = usage_mod.marker(project.dir)
        try:
            self._run_job_inner(job, project, log)
        finally:
            used = usage_mod.summary(project.dir, mark)
            if used.calls:
                with self._usage_lock:
                    self.run_usage = self.run_usage + used
                log(f"Claude usage: {used.short()} this run "
                    f"({usage_mod.summary(project.dir).short()} total for this video)")

    def _run_job_inner(self, job: Job, project: Project, log: Callable[[str], None]) -> None:
        try:
            if not project.script_md.exists():
                self._set(job, DRAFTING)
                from .ingest import import_notes

                import_notes(Path(job.source), project, job.pages or None)
                log("Claude is drafting the script...")
                sb = create_storyboard(project, parse_minutes(job.minutes), say=log,
                                       instructions=job.instructions, review=self.review)
                write_script(project.script_md, sb, job.name)
                log(f"script drafted: {len(sb.scenes)} scenes -> {project.script_md}")
            if not self.build_videos:
                self._set(job, DRAFTED, "review script.md, then run again with building on")
                return
            if self.stop_event.is_set():  # limit hit while this job was drafting
                self._set(job, PAUSED if self.limit_hit else DRAFTED)
                return
            self._set(job, BUILDING)
            sb = read_script(project.script_md)
            project.storyboard_json.write_text(sb.model_dump_json(indent=1), encoding="utf-8")
            missing = build(
                project, sb, self.quality, say=log, codegen_workers=2,
                render_workers=2 if self.parallel <= 2 else 1,
            )
            self._set(job, PARTIAL if missing else DONE, ", ".join(missing))
        except UsageLimitError as e:
            self.limit_hit = True
            self.stop_event.set()
            log(str(e))
            self._set(job, PAUSED, "run the queue again after your limit resets")
        except ScriptError as e:
            self._set(job, FAILED, "script.md has errors: " + "; ".join(e.errors[:3]))
        except Exception as e:  # one bad job must not kill the batch
            log(f"failed: {e}")
            self._set(job, FAILED, str(e)[:300])
