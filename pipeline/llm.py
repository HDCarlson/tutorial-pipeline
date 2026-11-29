"""Calls Claude through Claude Code's headless mode (`claude -p`), i.e. your Claude subscription.

No Anthropic API key is used: ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN are removed from the
child environment so Claude Code always falls back to the logged-in claude.ai account.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from . import config

T = TypeVar("T", bound=BaseModel)

_LIMIT_PATTERNS = re.compile(r"usage limit|rate limit|limit reached|quota|overloaded", re.I)


class ClaudeError(RuntimeError):
    pass


class UsageLimitError(ClaudeError):
    """Subscription limit hit - stop the run; everything so far is on disk, resume later."""


def _claude_bin() -> str:
    exe = config.find_claude()
    if not exe:
        raise ClaudeError(
            "Could not find the Claude Code CLI. Install it (irm https://claude.ai/install.ps1 | iex) "
            "and run `claude` once to log in with your subscription, or set CLAUDE_BIN."
        )
    return exe


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        env.pop(k, None)
    return env


def run_claude(
    prompt: str,
    *,
    system: str,
    cwd: Path,
    tools: list[str] | None = None,
    json_schema: dict | None = None,
    max_turns: int = 4,
) -> dict:
    """Run one stateless headless Claude Code call and return the parsed JSON envelope."""
    tools = tools or []
    with tempfile.NamedTemporaryFile(
        "w", suffix=".md", delete=False, encoding="utf-8"
    ) as sp:
        sp.write(system)
        system_file = sp.name
    cmd = [
        _claude_bin(), "-p",
        "--output-format", "json",
        "--model", config.MODEL,
        "--system-prompt-file", system_file,
        "--tools", ",".join(tools),
        "--max-turns", str(max_turns),
        "--no-session-persistence",
    ]
    if tools:
        cmd += ["--allowedTools", ",".join(tools)]
    if json_schema is not None:
        cmd += ["--json-schema", json.dumps(json_schema)]
    try:
        proc = subprocess.run(
            cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
            cwd=cwd, env=_child_env(), timeout=config.CLAUDE_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired as e:
        raise ClaudeError(f"claude -p timed out after {config.CLAUDE_TIMEOUT_S}s") from e
    finally:
        os.unlink(system_file)

    try:
        env = json.loads(proc.stdout)
    except json.JSONDecodeError:
        msg = (proc.stderr or proc.stdout or "").strip()[-2000:]
        if _LIMIT_PATTERNS.search(msg):
            raise UsageLimitError(f"Claude subscription limit: {msg}")
        raise ClaudeError(f"claude -p failed (exit {proc.returncode}): {msg}")

    if env.get("is_error") or env.get("subtype") != "success":
        msg = str(env.get("result") or env.get("subtype") or env)
        if _LIMIT_PATTERNS.search(msg) or env.get("api_error_status") == 429:
            raise UsageLimitError(f"Claude subscription limit: {msg}")
        raise ClaudeError(f"Claude returned an error ({env.get('subtype')}): {msg[:2000]}")
    return env


def ask_model(
    prompt: str, model_cls: type[T], *, system: str, cwd: Path,
    tools: list[str] | None = None, max_turns: int = 6,
) -> T:
    """Structured output: Claude Code enforces the JSON schema; Pydantic re-validates."""
    schema = model_cls.model_json_schema()
    last_err: Exception | None = None
    for _ in range(2):
        env = run_claude(
            prompt, system=system, cwd=cwd, tools=tools, json_schema=schema, max_turns=max_turns
        )
        data = env.get("structured_output")
        try:
            if data is None:
                return model_cls.model_validate_json(_strip_fence(env.get("result", "")))
            return model_cls.model_validate(data)
        except ValidationError as e:
            last_err = e
            prompt += f"\n\nYour previous answer failed validation:\n{e}\nReturn corrected JSON."
    raise ClaudeError(f"Could not get valid {model_cls.__name__}: {last_err}")


_FENCE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.S)


def ask_code(prompt: str, *, system: str, cwd: Path) -> str:
    """Ask for a single Python file; returns the contents of the (last) fenced block."""
    env = run_claude(prompt, system=system, cwd=cwd, tools=[], max_turns=2)
    text = env.get("result", "")
    blocks = _FENCE.findall(text)
    if not blocks:
        raise ClaudeError("Claude did not return a ```python code block.")
    return max(blocks, key=len).strip() + "\n"


def _strip_fence(s: str) -> str:
    m = re.search(r"```(?:json)?\s*\n(.*?)```", s, re.S)
    return m.group(1) if m else s


def load_prompt(name: str) -> str:
    return (config.PROMPTS_DIR / name).read_text(encoding="utf-8")
