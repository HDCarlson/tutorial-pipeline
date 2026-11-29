# Tutorial Pipeline

Turn lecture notes (PDF / Markdown / text) into 3Blue1Brown-style animated explainer videos.
Claude writes the script and the [Manim Community](https://www.manim.community/) animation code
**through your Claude subscription** (Claude Code headless mode, no API key). You can review and edit
each script before it is rendered, or queue many videos and build them in parallel.

```
notes.pdf --draft--> script.md --(you edit / revise)--> approve --> scenes/*.py --> renders/*.mp4 --> final.mp4 + final.srt
```

All commands below are run from the project folder. Setup is at the [end](#setup).

## Using the app (GUI)

```powershell
.venv\Scripts\python -m pipeline
```

The window has two tabs. Progress for both is shown in the log at the bottom.

### "One video" tab: make one video, reviewing the script first

1. Click **Browse...** and choose your notes (`.pdf`, `.md` or `.txt`).
2. **Pick the pages** (PDF only). Every page is listed with its first line of text. Click a page,
   Shift-click for a range, Ctrl-click to add/remove single pages, or type a range like `2-5, 8`
   and press Enter. **All** / **None** select everything / nothing. Only the selected pages are sent
   to Claude.
3. Check the **Project name** (it becomes the folder `output/<name>/`) and click
   **Draft script with Claude**. After a minute or two the script opens in your text editor.
4. Review it. Either edit and save the file yourself, or type a request such as
   `make scene 2 simpler` and click **Revise with Claude** (the previous version is kept as a backup).
5. Pick a **Quality** and click **Approve & build video**. The video opens when it is done.
   If you change the script and build again, only the scenes you changed are rebuilt.

### "Batch (several videos)" tab: make many videos in parallel

1. Add videos to the queue. Every row in the table is one video.
   - **Add PDFs / files...**: choose one or more files (Ctrl/Shift-click in the file dialog).
     Each whole file becomes one video.
   - **Add sections of a PDF...**: choose one PDF, then either
     - select pages (same picker as above), check the **Video name** and click **Add as video**.
       Select the next range and click **Add as video** again for each further section; or
     - enter **One video every N pages** and click **Add all sections** to split the whole PDF
       (e.g. 12 pages, N = 4 gives three videos: pages 1-4, 5-8 and 9-12).
   - **Remove selected** removes rows from the queue (their output folders are kept);
     **Clear finished** removes the videos that are done.
2. Choose the options:
   - **Mode**
     - *Draft scripts + build videos*: fully automatic, from notes to finished video.
     - *Draft scripts only (review first)*: stops after each script is written. Review/edit the
       scripts (double-click a row to open its folder, then edit `script.md`), then switch the mode
       to *Draft scripts + build videos* and click **Run queue** again to build them. Your edited
       scripts are used as they are.
   - **At once**: how many videos are made at the same time, 1-5 (default 5).
   - **Quality**: video resolution (Draft 480p is quickest to check results).
3. Click **Run queue**. The **Status** column shows each video's progress
   (`queued`, `drafting script`, `script ready`, `building video`, `done`, `failed` or
   `paused: usage limit`). Double-click a finished row to watch the video.
4. **Stop after running videos** stops new videos from starting; the ones in progress finish.

**When you hit your Claude usage limit:** the batch keeps going until Claude reports that your
subscription limit has been reached. Then no new videos are started, and unfinished ones are
marked `paused: usage limit`. Nothing is lost. After your limit resets, open the app and click
**Run queue** again: finished videos are skipped and paused ones continue where they stopped (already
drafted scripts and already rendered scenes are reused). The queue is saved in
`output/batch_queue.json`, so this works even after closing the app.

Running several videos at once uses your usage allowance faster and keeps your CPU busy rendering.
Lower **At once** if your computer becomes slow.

## Using the command line

The same features are available without the GUI.

### One video

```powershell
# 1. Draft the script (stops here for review). --pages is optional (PDF only).
.venv\Scripts\python -m pipeline make path\to\notes.pdf --name lesson1 --pages "2-5, 8"

# 2. Review output\lesson1\script.md: edit it by hand, and/or ask Claude:
.venv\Scripts\python -m pipeline revise lesson1 "add a numeric example to scene 3"

# 3. Build the video (quality: l = 480p draft, m = 720p default, h = 1080p, k = 4K)
.venv\Scripts\python -m pipeline approve lesson1 --quality m

# Edit script.md again and re-approve: only the changed scenes are regenerated/re-rendered.
# Don't like how a scene looks? Regenerate just its code:
.venv\Scripts\python -m pipeline approve lesson1 --regen scene_03
# Hand-edited output\lesson1\scenes\scene_03.py? Re-render it and re-assemble:
.venv\Scripts\python -m pipeline resume lesson1 --from render --only scene_03
.venv\Scripts\python -m pipeline status lesson1
# How much Claude usage did it take?
.venv\Scripts\python -m pipeline usage lesson1
```

### Batch

```powershell
# Several whole files, built 5 at a time:
.venv\Scripts\python -m pipeline batch week1.pdf week2.pdf notes.md

# Several sections of one PDF (file@pages):
.venv\Scripts\python -m pipeline batch lecture.pdf@1-4 lecture.pdf@5-9 "lecture.pdf@10-12, 15"

# Split a PDF into one video per 5 pages:
.venv\Scripts\python -m pipeline batch textbook.pdf --split 5

# Options: --draft-only (scripts only, review first), -j/--parallel 1-5 (default 5), -q/--quality l|m|h|k
.venv\Scripts\python -m pipeline batch week1.pdf week2.pdf --draft-only -j 3

# Continue the saved queue (e.g. after a usage limit, or to build after --draft-only):
.venv\Scripts\python -m pipeline batch
# Show the queue / remove finished videos from it:
.venv\Scripts\python -m pipeline batch --list
.venv\Scripts\python -m pipeline batch --clear-finished
```

Files you list are **added** to the saved queue, then every unfinished video in the queue runs. Batch
video folders are named after the file (and pages), e.g. `output/lecture-p1-4/`. If the usage limit
is reached the command exits with code 2; run `batch` again later to continue.

## Output files

Each video lives in `output/<name>/`:

| file | what |
|---|---|
| `script.md` | the editable script (captions + visual cues per scene) |
| `script.vN.md` | backups taken before each revise / re-draft |
| `notes.pdf` (or `.md`/`.txt`) | the notes Claude read (only the selected pages) |
| `storyboard.json` | the last *approved* script |
| `scenes/scene_NN.py` / `.log` | generated Manim code / render + auto-fix log |
| `renders/scene_NN.mp4` | per-scene videos |
| `final.mp4`, `final.srt` | the video and a subtitle file |
| `usage.jsonl` | one line per Claude call: tokens used, step, model (see [Usage tracking](#usage-tracking)) |

`output/batch_queue.json` holds the batch queue.

## Usage tracking

Every Claude call records the tokens it used, so you can see what a video costs against your
subscription limits:

- **GUI:** after each step (draft, revise, build) the log shows that step's usage and the video's
  running total; the project line shows the total; the batch table has a **Claude usage** column, and
  the end of a batch run shows the total for the run.
- **Command line:** `make`, `revise`, `approve` and `resume` print the step's usage at the end;
  `status <name>` shows the video's total; `batch --list` shows each queued video's usage.
- **`python -m pipeline usage`** lists every video with its calls, tokens and API value, plus the
  total and the average per finished video. **`python -m pipeline usage <name>`** breaks one
  video down by step (draft script / revisions / scene code / render fixes).

"API value" is Claude Code's estimate of what the same tokens would cost at API list prices. You are
**not** billed this on a subscription; it is just a single number for comparing videos and settings.

**How many videos fit in your plan?** Anthropic doesn't publish subscription limits as token counts,
so measure it: in Claude Code run `/usage` and note the percentage, build one typical video, and
check `/usage` again. If one video took 8%, about 12 fit in that usage window (your weekly limit
caps the total). Ways to fit more: stay on the default Sonnet model (Opus uses limits faster),
select fewer PDF pages, and keep scripts to fewer scenes (each scene is at least one Claude call).

## How it works

- **Claude calls** go through `claude -p` (Claude Code headless) using your logged-in subscription.
  `ANTHROPIC_API_KEY` is stripped from the child process so it can't silently bill an API account.
  The CLI is found via `CLAUDE_BIN`, `claude` on PATH, or the VS Code extension's bundled binary.
- **Model:** Sonnet by default: it is included with every plan that has Claude Code and uses your
  limits more slowly than Opus. For possibly better scripts and animation code, set the environment variable
  `PIPELINE_MODEL=opus` (PowerShell: `$env:PIPELINE_MODEL="opus"`, macOS/Linux:
  `export PIPELINE_MODEL=opus`) before starting. If your plan can't use the model you chose, the
  pipeline says so and switches to Sonnet automatically.
- **Isolation:** calls run with `--strict-mcp-config --setting-sources ""`, so your MCP connectors,
  hooks and settings are not loaded. Besides privacy, this matters for usage: connector tool definitions
  otherwise add about 15k input tokens to every call.
- **Usage limits vs. hiccups:** a subscription usage limit stops the run cleanly (see above).
  Short-lived errors such as rate limiting from many parallel calls, overloaded servers or network
  blips are retried automatically (after 20 s, 60 s and 180 s) instead of stopping anything.
- **Captions:** there is no voiceover. Every scene subclasses `EduScene`
  ([pipeline_runtime/style.py](pipeline_runtime/style.py)), whose `self.caption(text)` shows the caption
  strip and guarantees reading time. Colours/layout live there too.
- **Auto-fix:** if a scene fails to render, the traceback goes back to Claude (up to 3 times).
- **Prompts:** [pipeline/prompts/storyboard_system.md](pipeline/prompts/storyboard_system.md) (teaching
  style) and [pipeline/prompts/manim_system.md](pipeline/prompts/manim_system.md) (animation rules).

## Setup

Developed and tested on Windows 11 (ARM64). The code is plain Python and is written to run on
macOS/Linux too, but hasn't been tested there yet.

1. **Claude Code** (recent version), logged in with your **Claude subscription**: install it from
   <https://claude.com/claude-code>, run `claude` once and choose your claude.ai account.
   If Claude Code is logged into a Console (API) account instead, your usage is billed to that
   account. The pipeline finds Claude Code on PATH, in the Claude Code VS Code extension, or at
   `CLAUDE_BIN`, and tells you if it is missing, not logged in, or too old (`claude update`).
2. **ffmpeg** on PATH (Windows: `winget install Gyan.FFmpeg`, macOS: `brew install ffmpeg`,
   Linux: your package manager). Needed to join scenes into the final video.
3. **LaTeX** (recommended, for proper equations). Windows: MiKTeX (`winget install MiKTeX.MiKTeX`),
   then turn on automatic package installs with `initexmf --set-config-value="[MPM]AutoInstall=1"`.
   macOS: MacTeX; Linux: TeX Live. Without LaTeX, videos are still made but equations are drawn as
   plain text.
4. **Python 3.10-3.13**. From the project folder:
   ```powershell
   python -m venv .venv
   .venv\Scripts\python -m pip install -e ".[dev]"
   ```
   (macOS/Linux: `.venv/bin/python -m pip install -e ".[dev]"`; with uv:
   `uv venv .venv && uv pip install -e ".[dev]"`.) This also installs a `tutorial-pipeline` command,
   equivalent to `python -m pipeline`.
   - The GUI uses tkinter, which the python.org installers include. On Linux install your
     distribution's `python3-tk` package.
   - Python 3.14 isn't supported yet by all of manim's dependencies; use 3.12 or 3.13.
   - **Windows on ARM (e.g. Snapdragon laptops): use an x64 Python.** Several of manim's
     dependencies have no Windows ARM64 packages, so with an ARM64 Python the install fails asking
     for "Microsoft Visual C++ Build Tools". Install the *x64* ("AMD64") Python from python.org
     instead (it runs under Windows' emulation) and create the venv with it, e.g.
     `py -3.13 -m venv .venv` if that is your x64 Python, or with uv:
     `uv venv .venv --python cpython-3.12-windows-x86_64-none`. Check with
     `.venv\Scripts\python -c "import platform; print(platform.python_compiler())"`: it should
     say `AMD64`.

Check the setup: `.venv\Scripts\python -m pytest` (no Claude needed) and render the toolchain smoke
test `.venv\Scripts\python -m manim -ql examples\hello_scene.py MainScene`.

Videos are written to `output/` in the project folder. When installed with `pip install .` (not
`-e`), they go to `output/` in the folder you run the command from; set `PIPELINE_OUTPUT_DIR` to
choose another place.

## License

MIT - see [LICENSE](LICENSE).
