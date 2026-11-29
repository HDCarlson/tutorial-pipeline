"""Desktop GUI (tkinter).

Tab "One video": pick notes + pages, draft the script, review/revise it, build the video.
Tab "Batch":     queue several files and/or several page sections of a PDF, then build them in
                 parallel (up to 5 at once) until everything is done or the Claude usage limit hits.

Launched by `python -m pipeline` with no command. Long-running work runs on worker threads and
reports back through a queue polled by the Tk main loop (Tk itself is not thread-safe).
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import config
from . import usage as usage_mod
from .batch import (DRAFTED, FAILED, FINISHED, MAX_PARALLEL, PAUSED, QUEUED, BatchRunner, Job,
                    load_queue, make_job, save_queue, slug, split_specs, unique_name)
from .build import build
from .config import Project
from .ingest import SUPPORTED, describe_pages, import_notes, parse_pages
from . import llm
from .llm import ClaudeError, UsageLimitError, check_claude_cli
from .script_io import ScriptError, read_script, snapshot_version, write_script
from .storyboard import create_storyboard, parse_minutes, revise_storyboard

QUALITIES = {
    "Draft (480p, fast)": "l",
    "Standard (720p)": "m",
    "High (1080p)": "h",
    "4K (slow)": "k",
}
BATCH_MODES = {
    "Draft scripts + build videos": True,
    "Draft scripts only (review first)": False,
}
NOTE_TYPES = [("Lecture notes", " ".join(f"*{e}" for e in sorted(SUPPORTED))), ("All files", "*.*")]
GREY, RED = "#555", "#b00"


def _plain(msg: str) -> str:
    """Strip rich markup like [green]...[/] from pipeline log lines."""
    try:
        from rich.text import Text

        return Text.from_markup(msg).plain
    except Exception:
        return msg


def _open_path(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 - opening the user's own file in its default app
    else:
        import subprocess
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


# ----------------------------------------------------------------------------- page picker ---
class PagePicker(ttk.Frame):
    """Lists a PDF's pages (with their first line of text); select by clicking or typing a range."""

    def __init__(self, master, height: int = 8, on_change=None):
        super().__init__(master)
        self.path: Path | None = None
        self.n_pages = 0
        self._syncing = False
        self._q: queue.Queue = queue.Queue()
        self.on_change = on_change or (lambda: None)

        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        top = ttk.Frame(self)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        ttk.Label(top, text="Pages:").pack(side="left")
        self.spec_var = tk.StringVar(value="all")
        self.entry = ttk.Entry(top, textvariable=self.spec_var, width=22)
        self.entry.pack(side="left", padx=6)
        self.entry.bind("<Return>", lambda e: self._from_entry())
        self.entry.bind("<FocusOut>", lambda e: self._from_entry())
        self.all_btn = ttk.Button(top, text="All", width=6, command=lambda: self.select("all"))
        self.all_btn.pack(side="left", padx=2)
        self.none_btn = ttk.Button(top, text="None", width=6, command=self._clear)
        self.none_btn.pack(side="left", padx=2)
        self.status = ttk.Label(top, text="", foreground=GREY)
        self.status.pack(side="left", padx=10)

        self.listbox = tk.Listbox(self, selectmode="extended", height=height, activestyle="none",
                                  exportselection=False, font=("Segoe UI", 9))
        self.listbox.grid(row=1, column=0, sticky="nsew")
        sb = ttk.Scrollbar(self, orient="vertical", command=self.listbox.yview)
        sb.grid(row=1, column=1, sticky="ns")
        self.listbox.configure(yscrollcommand=sb.set)
        self.listbox.bind("<<ListboxSelect>>", lambda e: self._from_list())
        self._controls(False)
        self.after(100, self._poll)

    # public
    def load(self, path: Path) -> None:
        self.path = path
        self.n_pages = 0
        self.listbox.delete(0, "end")
        self._controls(False)
        if path.suffix.lower() == ".pdf":
            self.status.configure(text="Reading PDF...", foreground=GREY)
            threading.Thread(target=self._read, args=(path,), daemon=True).start()
        else:
            self.status.configure(text=f"{path.suffix} file - the whole file is used", foreground=GREY)
        self.on_change()

    @property
    def is_pdf(self) -> bool:
        return bool(self.path and self.path.suffix.lower() == ".pdf")

    @property
    def ready(self) -> bool:
        return bool(self.path) and (not self.is_pdf or self.n_pages > 0)

    def indices(self) -> list[int]:
        return list(self.listbox.curselection())

    def spec(self) -> str:
        """'' for the whole file, else e.g. '1-3, 5'. Raises ValueError if nothing is selected."""
        if not self.is_pdf:
            return ""
        idx = self.indices()
        if not idx:
            raise ValueError("Select at least one page.")
        return "" if len(idx) == self.n_pages else describe_pages(idx)

    def select(self, spec: str) -> None:
        self.spec_var.set(spec)
        self._from_entry()

    # internals
    def _read(self, path: Path):
        try:
            from pypdf import PdfReader

            lines = []
            for i, page in enumerate(PdfReader(str(path)).pages, 1):
                try:
                    text = page.extract_text() or ""
                except Exception:
                    text = ""
                first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "(no text - image only?)")
                lines.append(f"Page {i:>3}   {first[:90]}")
            self._q.put((path, lines, None))
        except Exception as e:
            self._q.put((path, [], str(e)))

    def _poll(self):
        try:
            while True:
                path, lines, err = self._q.get_nowait()
                if path != self.path:
                    continue  # another file was picked meanwhile
                if err:
                    self.status.configure(text=f"Could not read PDF: {err}", foreground=RED)
                    continue
                self.n_pages = len(lines)
                for ln in lines:
                    self.listbox.insert("end", ln)
                self._controls(True)
                self.select("all")
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _controls(self, on: bool):
        # (the listbox stays enabled: a disabled Tk listbox ignores inserts and selection changes)
        for w in (self.entry, self.all_btn, self.none_btn):
            w.configure(state="normal" if on else "disabled")

    def _clear(self):
        self.listbox.selection_clear(0, "end")
        self._from_list()

    def _from_entry(self):
        if self._syncing or not self.n_pages:
            return
        try:
            idx = parse_pages(self.spec_var.get(), self.n_pages)
        except ValueError as e:
            self.status.configure(text=str(e), foreground=RED)
            return
        self._syncing = True
        self.listbox.selection_clear(0, "end")
        for i in idx:
            self.listbox.selection_set(i)
        if idx:
            self.listbox.see(idx[0])
        self._syncing = False
        self._show(idx)

    def _from_list(self):
        if self._syncing or not self.n_pages:
            return
        idx = self.indices()
        self._syncing = True
        self.spec_var.set("all" if len(idx) == self.n_pages else describe_pages(idx))
        self._syncing = False
        self._show(idx)

    def _show(self, idx: list[int]):
        if idx:
            self.status.configure(text=f"Using {len(idx)} of {self.n_pages} pages", foreground=GREY)
        else:
            self.status.configure(text="No pages selected", foreground=RED)
        self.on_change()


# ------------------------------------------------------------------------------------- app ---
class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.q: queue.Queue = queue.Queue()
        self.busy = False            # a one-video task is running
        self.runner: BatchRunner | None = None
        self.jobs: list[Job] = [j for j in load_queue()]
        for j in self.jobs:          # anything "in progress" from a crashed/closed session restarts
            if j.status not in FINISHED and j.status not in (PAUSED, FAILED, DRAFTED):
                j.status = QUEUED

        root.title("Tutorial Pipeline - notes to video")
        self.quality_var = tk.StringVar(value="Standard (720p)")
        self._build_ui()
        self._refresh_all()
        root.after(100, self._poll)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        # size the window to its contents (works at any DPI scaling), capped to the screen
        root.update_idletasks()
        w, h = root.winfo_reqwidth(), root.winfo_reqheight()
        h = min(h, int(root.winfo_screenheight() * 0.85))
        root.minsize(w, min(h, int(root.winfo_screenheight() * 0.6)))
        root.geometry(f"{max(w, int(root.winfo_screenwidth() * 0.45))}x{h}")

        llm.on_notice = self._say  # e.g. "your plan can't use opus - switching to sonnet"
        self.log(f"Model: {config.MODEL} (set PIPELINE_MODEL to change).")
        threading.Thread(target=lambda: self._say(
            f"WARNING: {p}" if (p := check_claude_cli()) else "Claude Code: OK"), daemon=True).start()
        if not config.has_ffmpeg():
            self.log(f"WARNING: {config.FFMPEG_HELP}")
        if not config.has_latex():
            self.log("Note: LaTeX not found - equations will be drawn without MathTex.")
        if self.jobs:
            self.log(f"Loaded batch queue: {len(self.jobs)} video(s).")

    # ------------------------------------------------------------------------------ layout --
    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=8)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(0, weight=3)
        outer.rowconfigure(1, weight=1)

        nb = ttk.Notebook(outer)
        nb.grid(row=0, column=0, sticky="nsew")
        single = ttk.Frame(nb, padding=6)
        batch = ttk.Frame(nb, padding=6)
        nb.add(single, text="  One video  ")
        nb.add(batch, text="  Batch (several videos)  ")
        self._build_single(single)
        self._build_batch(batch)

        f = ttk.LabelFrame(outer, text="Progress")
        f.grid(row=1, column=0, sticky="nsew", pady=(6, 0))
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)
        self.progress = ttk.Progressbar(f, mode="determinate")
        self.progress.grid(row=0, column=0, sticky="ew", padx=8, pady=4)
        self.log_box = ScrolledText(f, height=8, wrap="word", state="disabled", font=("Consolas", 9))
        self.log_box.grid(row=1, column=0, sticky="nsew", padx=8, pady=4)

    def _build_single(self, tab: ttk.Frame):
        pad = {"padx": 8, "pady": 4}
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)

        f1 = ttk.LabelFrame(tab, text="1. Notes")
        f1.grid(row=0, column=0, sticky="ew", **pad)
        f1.columnconfigure(1, weight=1)
        ttk.Label(f1, text="File:").grid(row=0, column=0, sticky="w", **pad)
        self.file_var = tk.StringVar()
        ttk.Entry(f1, textvariable=self.file_var, state="readonly").grid(row=0, column=1, sticky="ew", **pad)
        self.browse_btn = ttk.Button(f1, text="Browse...", command=self.browse)
        self.browse_btn.grid(row=0, column=2, **pad)

        f2 = ttk.LabelFrame(tab, text="Pages to use (PDF only) - click, Shift-click or Ctrl-click, "
                                       "or type a range")
        f2.grid(row=1, column=0, sticky="nsew", **pad)
        f2.columnconfigure(0, weight=1)
        f2.rowconfigure(0, weight=1)
        self.picker = PagePicker(f2, height=8)
        self.picker.grid(row=0, column=0, sticky="nsew", **pad)

        f3 = ttk.LabelFrame(tab, text="2. Draft the script")
        f3.grid(row=2, column=0, sticky="ew", **pad)
        f3.columnconfigure(1, weight=1)
        ttk.Label(f3, text="Project name:").grid(row=0, column=0, sticky="w", **pad)
        self.name_var = tk.StringVar()
        self.name_var.trace_add("write", lambda *a: self._refresh_all())
        ttk.Entry(f3, textvariable=self.name_var).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Label(f3, text="Length (min):").grid(row=0, column=2, sticky="w", **pad)
        self.minutes_var = tk.StringVar()
        ttk.Entry(f3, textvariable=self.minutes_var, width=7).grid(row=0, column=3, **pad)
        self.draft_btn = ttk.Button(f3, text="Draft script with Claude", command=self.draft)
        self.draft_btn.grid(row=0, column=4, **pad)
        self.project_info = ttk.Label(f3, text="", foreground=GREY)
        self.project_info.grid(row=1, column=0, columnspan=5, sticky="w", **pad)
        ttk.Label(f3, text="Length: e.g. 5-7, or leave empty to let Claude decide.",
                  foreground=GREY).grid(row=2, column=0, columnspan=5, sticky="w", **pad)

        f4 = ttk.LabelFrame(tab, text="3. Review, then build the video")
        f4.grid(row=3, column=0, sticky="ew", **pad)
        f4.columnconfigure(1, weight=1)
        self.open_script_btn = ttk.Button(f4, text="Open script to edit", command=self.open_script)
        self.open_script_btn.grid(row=0, column=0, sticky="w", **pad)
        ttk.Label(f4, text="Edit and save it, or ask Claude for changes:",
                  foreground=GREY).grid(row=0, column=1, columnspan=2, sticky="w", **pad)
        self.revise_var = tk.StringVar()
        rev = ttk.Entry(f4, textvariable=self.revise_var)
        rev.grid(row=1, column=0, columnspan=2, sticky="ew", **pad)
        rev.bind("<Return>", lambda e: self.revise())
        self.revise_btn = ttk.Button(f4, text="Revise with Claude", command=self.revise)
        self.revise_btn.grid(row=1, column=2, **pad)
        row = ttk.Frame(f4)
        row.grid(row=2, column=0, columnspan=3, sticky="ew", **pad)
        ttk.Label(row, text="Quality:").pack(side="left")
        ttk.Combobox(row, textvariable=self.quality_var, values=list(QUALITIES), state="readonly",
                     width=18).pack(side="left", padx=6)
        self.build_btn = ttk.Button(row, text="Approve & build video", command=self.build_video)
        self.build_btn.pack(side="left", padx=6)
        self.open_folder_btn = ttk.Button(row, text="Open folder", command=self.open_folder)
        self.open_folder_btn.pack(side="right", padx=(6, 0))
        self.open_video_btn = ttk.Button(row, text="Open video", command=self.open_video)
        self.open_video_btn.pack(side="right", padx=6)

    def _build_batch(self, tab: ttk.Frame):
        pad = {"padx": 8, "pady": 4}
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)

        top = ttk.Frame(tab)
        top.grid(row=0, column=0, sticky="ew", **pad)
        self.add_files_btn = ttk.Button(top, text="Add PDFs / files...", command=self.batch_add_files)
        self.add_files_btn.pack(side="left")
        self.add_sections_btn = ttk.Button(top, text="Add sections of a PDF...", command=self.batch_add_sections)
        self.add_sections_btn.pack(side="left", padx=6)
        self.remove_btn = ttk.Button(top, text="Remove selected", command=self.batch_remove)
        self.remove_btn.pack(side="left", padx=6)
        self.clear_btn = ttk.Button(top, text="Clear finished", command=self.batch_clear_finished)
        self.clear_btn.pack(side="left")

        f = ttk.Frame(tab)
        f.grid(row=1, column=0, sticky="nsew", **pad)
        f.columnconfigure(0, weight=1)
        f.rowconfigure(0, weight=1)
        cols = ("name", "source", "pages", "minutes", "usage", "status")
        self.tree = ttk.Treeview(f, columns=cols, show="headings", selectmode="extended", height=10)
        for c, label, width, stretch in (("name", "Video (folder in output/)", 240, True),
                                         ("source", "Notes file", 200, True),
                                         ("pages", "Pages", 90, False),
                                         ("minutes", "Length", 70, False),
                                         ("usage", "Claude usage", 130, False),
                                         ("status", "Status", 230, True)):
            self.tree.heading(c, text=label)
            self.tree.column(c, width=width, stretch=stretch)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(f, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<Double-1>", lambda e: self.batch_open_selected())
        ttk.Label(tab, text="Double-click a video to open it (or its folder to review the script).",
                  foreground=GREY).grid(row=2, column=0, sticky="w", padx=8)

        opts = ttk.Frame(tab)
        opts.grid(row=3, column=0, sticky="ew", **pad)
        ttk.Label(opts, text="Mode:").pack(side="left")
        self.mode_var = tk.StringVar(value=next(iter(BATCH_MODES)))
        ttk.Combobox(opts, textvariable=self.mode_var, values=list(BATCH_MODES), state="readonly",
                     width=30).pack(side="left", padx=6)
        ttk.Label(opts, text="At once:").pack(side="left", padx=(10, 0))
        self.parallel_var = tk.IntVar(value=MAX_PARALLEL)
        ttk.Spinbox(opts, from_=1, to=MAX_PARALLEL, textvariable=self.parallel_var, width=4,
                    state="readonly").pack(side="left", padx=6)
        ttk.Label(opts, text="Length (min):").pack(side="left", padx=(10, 0))
        self.batch_minutes_var = tk.StringVar()
        ttk.Entry(opts, textvariable=self.batch_minutes_var, width=6).pack(side="left", padx=6)
        ttk.Label(opts, text="Quality:").pack(side="left", padx=(10, 0))
        ttk.Combobox(opts, textvariable=self.quality_var, values=list(QUALITIES), state="readonly",
                     width=18).pack(side="left", padx=6)

        run = ttk.Frame(tab)
        run.grid(row=4, column=0, sticky="ew", **pad)
        self.run_btn = ttk.Button(run, text="Run queue", command=self.batch_run)
        self.run_btn.pack(side="left")
        self.stop_btn = ttk.Button(run, text="Stop after running videos", command=self.batch_stop)
        self.stop_btn.pack(side="left", padx=6)
        self.batch_info = ttk.Label(run, text="", foreground=GREY)
        self.batch_info.pack(side="left", padx=10)

    # ---------------------------------------------------------------------------- helpers --
    def log(self, msg: str):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", _plain(msg) + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _say(self, msg: str):
        """Thread-safe logger handed to the pipeline."""
        self.q.put(("log", msg))

    def _poll(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "job":
                    self._update_job_row(payload)
                elif kind == "done":
                    self.busy = False
                    self._refresh_all()
                    if payload:
                        payload()
                elif kind == "batch_done":
                    self.runner = None
                    self._refresh_all()
                    if payload:
                        messagebox.showinfo("Batch", payload)
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def _working(self) -> bool:
        return self.busy or self.runner is not None

    def _refresh_all(self):
        working = self._working()
        if working:
            if str(self.progress.cget("mode")) != "indeterminate":
                self.progress.configure(mode="indeterminate")
                self.progress.start(12)
        else:
            self.progress.stop()
            self.progress.configure(mode="determinate", value=0)
        st = lambda ok: "normal" if ok and not working else "disabled"  # noqa: E731

        # one-video tab
        p = self._project()
        has_script = bool(p and p.script_md.exists())
        has_video = bool(p and p.final_mp4.exists())
        if not p:
            self.project_info.configure(text="Name the project (a folder under output/).")
        elif has_script:
            info_file = p.dir / "notes_source.json"
            extra = ""
            if info_file.exists():
                info = json.loads(info_file.read_text("utf-8"))
                extra = f" (from {info.get('source')}" + (
                    f", pages {info['pages']})" if info.get("pages") else ")")
            used = usage_mod.summary(p.dir)
            used_txt = f" Claude usage so far: {used.short()}." if used.calls else ""
            self.project_info.configure(
                text=f"Existing project: output/{p.name}{extra}. Drafting again replaces its script."
                     f"{used_txt}")
        else:
            self.project_info.configure(text=f"New project: output/{p.name}")
        for b, ok in ((self.browse_btn, True), (self.draft_btn, True),
                      (self.open_script_btn, has_script), (self.revise_btn, has_script),
                      (self.build_btn, has_script)):
            b.configure(state=st(ok))
        self.open_video_btn.configure(state="normal" if has_video else "disabled")
        self.open_folder_btn.configure(state="normal" if p and p.dir.exists() else "disabled")

        # batch tab
        for b in (self.add_files_btn, self.add_sections_btn, self.remove_btn, self.clear_btn):
            b.configure(state=st(True))
        self.run_btn.configure(state=st(bool(self.jobs)))
        self.stop_btn.configure(state="normal" if self.runner and not self.runner.stop_event.is_set()
                                else "disabled")
        self._refresh_tree()

    def _refresh_tree(self):
        existing = set(self.tree.get_children())
        wanted = {j.name for j in self.jobs}
        for iid in existing - wanted:
            self.tree.delete(iid)
        for j in self.jobs:
            vals = (j.name, Path(j.source).name, j.label_pages(), j.minutes or "auto",
                    usage_mod.summary(j.project.dir).short(),
                    j.status + (f" - {j.message}" if j.message else ""))
            if j.name in existing:
                self.tree.item(j.name, values=vals)
            else:
                self.tree.insert("", "end", iid=j.name, values=vals)
        counts: dict[str, int] = {}
        for j in self.jobs:
            counts[j.status] = counts.get(j.status, 0) + 1
        self.batch_info.configure(text=" · ".join(f"{n} {s}" for s, n in counts.items()) or "Queue is empty")

    def _update_job_row(self, job: Job):
        if self.tree.exists(job.name):
            self._refresh_tree()

    def _run(self, label: str, work, on_success=None, project: Project | None = None):
        """Run one-video `work()` on a worker thread; errors are logged and shown in a dialog.

        With `project`, the Claude usage of this step is logged when it ends (success or not).
        """
        if self._working():
            return
        self.busy = True
        self._refresh_all()
        mark = usage_mod.marker(project.dir) if project else 0

        def report_usage():
            if project:
                step = usage_mod.summary(project.dir, mark)
                if step.calls:
                    self._say(f"Claude usage for this step: {step.long()}")
                    self._say(f"Total for {project.name} so far: {usage_mod.summary(project.dir).short()}")
        self.log(f"\n=== {label} ===")

        def target():
            after = None
            try:
                try:
                    work()
                finally:
                    report_usage()
                after = on_success
            except UsageLimitError as e:
                self._say(f"{e}\nYour progress is saved - try again when your limit resets.")
                after = lambda: messagebox.showwarning("Usage limit", "Claude subscription limit reached.\n"
                                                       "Progress is saved; try again later.")
            except ScriptError as e:
                self._say("script.md has problems:\n  " + "\n  ".join(e.errors))
                after = lambda: messagebox.showerror("Script problems", "\n".join(e.errors[:15]))
            except (ClaudeError, ValueError, FileNotFoundError) as e:
                self._say(f"Error: {e}")
                after = lambda: messagebox.showerror("Error", str(e)[:1500])
            except Exception as e:  # keep the GUI alive on unexpected failures
                import traceback
                self._say(traceback.format_exc())
                after = lambda: messagebox.showerror("Unexpected error", repr(e)[:1500])
            self.q.put(("done", after))

        threading.Thread(target=target, daemon=True).start()

    def _project(self) -> Project | None:
        name = self.name_var.get().strip()
        return Project(slug(name)) if name else None

    def _on_close(self):
        if self._working() and not messagebox.askyesno(
                "Quit?", "Work is still running. Quit anyway? (Finished work is kept; the batch "
                         "queue can be run again later.)"):
            return
        self.root.destroy()

    # -------------------------------------------------------------------- one-video actions --
    def browse(self):
        path = filedialog.askopenfilename(title="Choose your lecture notes", filetypes=NOTE_TYPES)
        if not path:
            return
        path = Path(path)
        self.file_var.set(str(path))
        if not self.name_var.get().strip():
            self.name_var.set(slug(path.stem))
        self.picker.load(path)

    def draft(self):
        if not self._claude_ok():
            return
        if not self.picker.path:
            messagebox.showinfo("No notes", "Choose a notes file first.")
            return
        project = self._project()
        if not project:
            messagebox.showinfo("No name", "Enter a project name.")
            return
        if not self.picker.ready:
            messagebox.showinfo("Please wait", "Still reading the PDF's pages.")
            return
        try:
            pages = self.picker.spec()
            target = parse_minutes(self.minutes_var.get())
        except ValueError as e:
            messagebox.showwarning("Check your input", str(e))
            return
        if project.script_md.exists() and not messagebox.askyesno(
            "Replace script?",
            f"output/{project.name} already has a script. Draft a new one and replace it?\n"
            "(The current one is kept as a script.vN.md backup.)",
        ):
            return
        notes = self.picker.path

        def work():
            if project.script_md.exists():
                self._say(f"Backed up old script to {snapshot_version(project.script_md).name}")
            dest = import_notes(notes, project, pages)
            used = f" (pages {pages})" if pages else ""
            self._say(f"Imported {notes.name}{used} -> {dest.name}")
            self._say("Claude is reading the notes and drafting the script (a minute or two)...")
            sb = create_storyboard(project, target, say=self._say)
            write_script(project.script_md, sb, project.name)
            total = round(sb.estimated_seconds())
            self._say(f"Drafted '{sb.title}': {len(sb.scenes)} scenes, about {total // 60}m{total % 60:02d}s")
            for i, s in enumerate(sb.scenes, 1):
                self._say(f"  {i}. {s.title}")
            self._say("Review the script (Open script to edit), then Approve & build.")

        self._run("Drafting script", work, on_success=self.open_script, project=project)

    def open_script(self):
        p = self._project()
        if p and p.script_md.exists():
            _open_path(p.script_md)

    def revise(self):
        p = self._project()
        text = self.revise_var.get().strip()
        if not p or not p.script_md.exists() or not self._claude_ok():
            return
        if not text:
            messagebox.showinfo("Revise", "Type what you'd like changed, e.g. \"make scene 2 simpler\".")
            return

        def work():
            current = read_script(p.script_md)  # validates any hand edits first
            self._say(f"Asking Claude: {text}")
            new = revise_storyboard(p, current, text)
            backup = snapshot_version(p.script_md)
            write_script(p.script_md, new, p.name)
            changed = sum(1 for i, s in enumerate(new.scenes)
                          if i >= len(current.scenes) or s != current.scenes[i])
            self._say(f"Script updated ({changed} scene(s) changed, {len(new.scenes)} scenes). "
                      f"Previous version: {backup.name}")

        self._run("Revising script", work, on_success=lambda: self.revise_var.set(""), project=p)

    def _can_render(self) -> bool:
        if not config.has_ffmpeg():
            messagebox.showerror("ffmpeg missing", config.FFMPEG_HELP)
            return False
        return True

    def _claude_ok(self) -> bool:
        if problem := check_claude_cli():
            messagebox.showerror("Claude Code", problem)
            return False
        return True

    def build_video(self):
        p = self._project()
        if not p or not p.script_md.exists() or not self._claude_ok() or not self._can_render():
            return
        quality = QUALITIES[self.quality_var.get()]

        def work():
            sb = read_script(p.script_md)
            p.storyboard_json.write_text(sb.model_dump_json(indent=1), encoding="utf-8")
            self._say(f"Approved script: {len(sb.scenes)} scenes. Only changed scenes are rebuilt.")
            build(p, sb, quality, say=self._say)

        self._run("Building video", work, on_success=self.open_video, project=p)

    def open_video(self):
        p = self._project()
        if p and p.final_mp4.exists():
            _open_path(p.final_mp4)

    def open_folder(self):
        p = self._project()
        if p and p.dir.exists():
            _open_path(p.dir)

    # ------------------------------------------------------------------------ batch actions --
    def _add_jobs(self, new: list[Job]):
        try:
            parse_minutes(self.batch_minutes_var.get())
            minutes = self.batch_minutes_var.get().strip()
        except ValueError as e:
            messagebox.showwarning("Length", f"{e}\nThe videos were added without a target length.")
            minutes = ""
        for j in new:
            j.minutes = minutes
        self.jobs += new
        save_queue(self.jobs)
        for j in new:
            length = f", {j.minutes} min" if j.minutes else ""
            self.log(f"Queued {j.name} ({Path(j.source).name}, pages {j.label_pages()}{length})")
        self._refresh_all()

    def batch_add_files(self):
        paths = filedialog.askopenfilenames(title="Choose notes files (one video each)",
                                            filetypes=NOTE_TYPES)
        taken = {j.name for j in self.jobs}
        new, errors = [], []
        for p in paths:
            try:
                new.append(make_job(Path(p), "", taken))
            except ValueError as e:
                errors.append(str(e))
        if new:
            self._add_jobs(new)
        if errors:
            messagebox.showwarning("Some files skipped", "\n".join(errors))

    def batch_add_sections(self):
        SectionsDialog(self)

    def batch_remove(self):
        sel = set(self.tree.selection())
        if not sel:
            return
        self.jobs = [j for j in self.jobs if j.name not in sel]
        save_queue(self.jobs)
        self.log(f"Removed {len(sel)} video(s) from the queue (their output folders are kept).")
        self._refresh_all()

    def batch_clear_finished(self):
        before = len(self.jobs)
        self.jobs = [j for j in self.jobs if j.status not in FINISHED]
        save_queue(self.jobs)
        self.log(f"Cleared {before - len(self.jobs)} finished video(s) from the queue.")
        self._refresh_all()

    def batch_open_selected(self):
        for name in self.tree.selection()[:1]:
            p = Project(name)
            if p.final_mp4.exists():
                _open_path(p.final_mp4)
            elif p.dir.exists():
                _open_path(p.dir)

    def batch_run(self):
        if self._working() or not self.jobs or not self._claude_ok():
            return
        build_videos = BATCH_MODES[self.mode_var.get()]
        if build_videos and not self._can_render():
            return
        runner = BatchRunner(
            self.jobs, build_videos=build_videos, parallel=int(self.parallel_var.get()),
            quality=QUALITIES[self.quality_var.get()], say=self._say,
            on_update=lambda job: self.q.put(("job", job)),
        )
        if not runner.pending():
            messagebox.showinfo("Batch", "Nothing to do - every video in the queue is already "
                                         + ("finished." if build_videos else "drafted or finished."))
            return
        self.runner = runner
        self._refresh_all()
        self.log("\n=== Batch ===")

        def target():
            msg = None
            try:
                runner.run()
                if runner.limit_hit:
                    msg = ("Claude usage limit reached.\n\nUnfinished videos are paused. Click "
                           "'Run queue' again after your limit resets - finished work is kept.")
            except Exception as e:
                import traceback
                self._say(traceback.format_exc())
                msg = f"Batch stopped with an error: {e!r}"
            self.q.put(("batch_done", msg))

        threading.Thread(target=target, daemon=True).start()

    def batch_stop(self):
        if self.runner:
            self.runner.stop()
            self.log("Stopping: no new videos will start; running ones finish first.")
            self._refresh_all()


class SectionsDialog:
    """Pick one PDF, then add page ranges of it as separate videos (by hand or split every N pages)."""

    def __init__(self, app: App):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title("Add sections of a PDF")
        self.win.transient(app.root)
        pad = {"padx": 8, "pady": 4}
        frm = ttk.Frame(self.win, padding=10)
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(1, weight=1)
        frm.rowconfigure(1, weight=1)

        ttk.Label(frm, text="PDF:").grid(row=0, column=0, sticky="w", **pad)
        self.file_var = tk.StringVar()
        ttk.Entry(frm, textvariable=self.file_var, state="readonly").grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(frm, text="Browse...", command=self.browse).grid(row=0, column=2, **pad)

        self.picker = PagePicker(frm, height=12, on_change=self._suggest_name)
        self.picker.grid(row=1, column=0, columnspan=3, sticky="nsew", **pad)

        one = ttk.LabelFrame(frm, text="Add the selected pages as one video")
        one.grid(row=2, column=0, columnspan=3, sticky="ew", **pad)
        one.columnconfigure(1, weight=1)
        ttk.Label(one, text="Video name:").grid(row=0, column=0, sticky="w", **pad)
        self.name_var = tk.StringVar()
        ttk.Entry(one, textvariable=self.name_var).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(one, text="Add as video", command=self.add_selection).grid(row=0, column=2, **pad)
        ttk.Label(one, text="Select another range afterwards and add again for the next section.",
                  foreground=GREY).grid(row=1, column=0, columnspan=3, sticky="w", **pad)

        many = ttk.LabelFrame(frm, text="Or split the whole PDF into equal sections")
        many.grid(row=3, column=0, columnspan=3, sticky="ew", **pad)
        ttk.Label(many, text="One video every").pack(side="left", padx=8, pady=6)
        self.chunk_var = tk.IntVar(value=5)
        ttk.Spinbox(many, from_=1, to=500, textvariable=self.chunk_var, width=5).pack(side="left")
        ttk.Label(many, text="pages").pack(side="left", padx=6)
        ttk.Button(many, text="Add all sections", command=self.add_chunks).pack(side="left", padx=8)

        bottom = ttk.Frame(frm)
        bottom.grid(row=4, column=0, columnspan=3, sticky="ew", **pad)
        self.added_label = ttk.Label(bottom, text="", foreground=GREY)
        self.added_label.pack(side="left")
        ttk.Button(bottom, text="Done", command=self.win.destroy).pack(side="right")
        self.added = 0

        self.win.update_idletasks()
        self.win.minsize(self.win.winfo_reqwidth(), self.win.winfo_reqheight())
        self.browse()

    def browse(self):
        path = filedialog.askopenfilename(parent=self.win, title="Choose a PDF",
                                          filetypes=[("PDF", "*.pdf")])
        if path:
            self.file_var.set(path)
            self.picker.load(Path(path))
        self.win.lift()

    def _suggest_name(self):
        if not self.picker.path:
            return
        try:
            spec = self.picker.spec()
        except ValueError:
            return
        base = slug(self.picker.path.stem)
        self.name_var.set(slug(base + (f"-p{spec}" if spec else "")))

    def _taken(self) -> set[str]:
        return {j.name for j in self.app.jobs}

    def add_selection(self):
        if not self.picker.ready:
            return
        try:
            spec = self.picker.spec()
            taken = self._taken()
            job = make_job(self.picker.path, spec, taken)
            wanted = slug(self.name_var.get()) if self.name_var.get().strip() else ""
            if wanted and wanted != job.name:
                taken.discard(job.name)
                job.name = unique_name(wanted, taken)
        except ValueError as e:
            messagebox.showwarning("Can't add", str(e), parent=self.win)
            return
        self.app._add_jobs([job])
        self._added(1)

    def add_chunks(self):
        if not self.picker.ready or not self.picker.is_pdf:
            return
        try:
            chunk = int(self.chunk_var.get())
            taken = self._taken()
            jobs = [make_job(self.picker.path, s, taken) for s in split_specs(self.picker.n_pages, chunk)]
        except (ValueError, tk.TclError) as e:
            messagebox.showwarning("Can't add", str(e), parent=self.win)
            return
        self.app._add_jobs(jobs)
        self._added(len(jobs))

    def _added(self, n: int):
        self.added += n
        self.added_label.configure(text=f"Added {self.added} video(s) to the queue.")


def run_gui() -> None:
    if sys.platform == "win32":  # crisp text on high-DPI screens
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    try:
        ttk.Style(root).theme_use("vista" if sys.platform == "win32" else "clam")
    except tk.TclError:
        pass
    # Treeview rows don't scale with DPI on their own - size them from the font
    from tkinter import font as tkfont
    line = tkfont.nametofont("TkDefaultFont").metrics("linespace")
    ttk.Style(root).configure("Treeview", rowheight=int(line * 1.5))
    App(root)
    root.mainloop()
