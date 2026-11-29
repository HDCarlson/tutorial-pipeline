# Tutorial Pipeline

Turn lecture notes (PDF / Markdown / text) into a 3Blue1Brown-style animated explainer video.
Claude writes the script and the [Manim Community](https://www.manim.community/) animation code
**through your Claude subscription** (Claude Code headless mode, no API key). You review and edit
the script before anything is rendered.

```
notes.pdf --make--> script.md --(you edit / revise)--> approve --> scenes/*.py --> renders/*.mp4 --> final.mp4 + final.srt
```

## Usage

```powershell
# 1. Draft the script (stops here for review)
.venv\Scripts\python -m pipeline make path\to\notes.pdf --name lesson1

# 2. Review output\lesson1\script.md - edit it by hand, and/or ask Claude:
.venv\Scripts\python -m pipeline revise lesson1 "add a numeric example to scene 3"

# 3. Build the video (l=480p15 draft, m=720p30 default, h=1080p60, k=4K)
.venv\Scripts\python -m pipeline approve lesson1 --quality m

# Change script.md again and re-approve: only the changed scenes are regenerated/re-rendered.
# Don't like how a scene looks? Regenerate just its code:
.venv\Scripts\python -m pipeline approve lesson1 --regen scene_03
# Hand-edited output\lesson1\scenes\scene_03.py? Re-render it and re-assemble:
.venv\Scripts\python -m pipeline resume lesson1 --from render --only scene_03
.venv\Scripts\python -m pipeline status lesson1
```

Each project lives in `output/<name>/`:

| file | what |
|---|---|
| `script.md` | the editable script (captions + visual cues per scene) |
| `script.vN.md` | backups taken before each `revise` |
| `storyboard.json` | the last *approved* script |
| `scenes/scene_NN.py` / `.log` | generated Manim code / render + auto-fix log |
| `renders/scene_NN.mp4` | per-scene videos |
| `final.mp4`, `final.srt` | the video and a subtitle file |

## How it works

- **Claude calls** go through `claude -p` (Claude Code headless) using your logged-in subscription.
  `ANTHROPIC_API_KEY` is stripped from the child process so it can't silently bill an API account.
  The CLI is found via `CLAUDE_BIN`, `claude` on PATH, or the VS Code extension's bundled binary.
  Set `PIPELINE_MODEL=sonnet` to use a lighter model (default `opus`).
- **Usage limits:** if your subscription limit is hit, the run stops cleanly; re-run the same command
  later and finished scenes are skipped.
- **Captions:** there is no voiceover. Every scene subclasses `EduScene`
  ([pipeline_runtime/style.py](pipeline_runtime/style.py)), whose `self.caption(text)` shows the caption
  strip and guarantees reading time. Colours/layout live there too.
- **Auto-fix:** if a scene fails to render, the traceback goes back to Claude (up to 3 times).
- Prompts: [pipeline/prompts/storyboard_system.md](pipeline/prompts/storyboard_system.md) (teaching
  style) and [pipeline/prompts/manim_system.md](pipeline/prompts/manim_system.md) (animation rules).

## Setup

Developed and tested on Windows 11 (ARM64); the code is plain Python and should also run on macOS/Linux.

1. Claude Code CLI logged in with your Claude subscription (`claude` once, pick the claude.ai account).
2. A Python 3.10-3.13 venv with the dependencies:
   `uv venv .venv --python 3.12` then
   `uv pip install --python .venv\Scripts\python.exe manim pydantic typer pytest`.
   On Windows on ARM, manim has no native ARM64 wheels, so use x64 Python instead
   (`--python cpython-3.12-windows-x86_64-none`); it runs under emulation.
3. MiKTeX (`winget install MiKTeX.MiKTeX`) with auto package install:
   `initexmf --set-config-value="[MPM]AutoInstall=1"`. Without LaTeX the pipeline still works but
   avoids `MathTex`.
4. ffmpeg on PATH.

Tests: `.venv\Scripts\python -m pytest`. Toolchain smoke test (no Claude):
`.venv\Scripts\python -m manim -ql examples\hello_scene.py MainScene`.

## License

MIT - see [LICENSE](LICENSE).
