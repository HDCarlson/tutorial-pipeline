"""Calls Claude through Claude Code's headless mode (`claude -p`), i.e. your Claude subscription.

No Anthropic API key is used: ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN are removed from the
child environment so Claude Code always falls back to the logged-in claude.ai account.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, TypeVar

from pydantic import BaseModel, ValidationError

from . import config, usage

T = TypeVar("T", bound=BaseModel)

# Subscription usage limit (lasts hours): stop and let the user resume later.
_USAGE_LIMIT = re.compile(
    r"usage limit|limit reached|hit your (?:usage |session |weekly )?limit|out of (?:usage|credits)"
    r"|resets? (?:at |in )?\d",
    re.I,
)
# Short-lived trouble (bursty parallel calls, flaky network): wait and retry.
_TRANSIENT = re.compile(
    r"rate.?limit|too many requests|overloaded|\b(?:429|500|502|503|529)\b|unable to connect"
    r"|ssl|econnreset|socket hang up|timed? ?out|network",
    re.I,
)
RETRY_DELAYS_S = (20, 60, 180)
# The account can't use the requested model (e.g. Opus on a plan without it).
_MODEL_UNAVAILABLE = re.compile(
    r"issue with the selected model|may not have access to it|unrecognized_model"
    r"|model\S* (?:is )?not (?:found|available|supported)",
    re.I,
)
# Claude Code isn't logged in / its login expired.
_NOT_LOGGED_IN = re.compile(
    r"/login|not logged in|please log ?in|invalid api key|authentication_error|token (?:has )?expired",
    re.I,
)
LOGIN_HELP = ("Claude Code is not logged in. Run `claude` in a terminal and log in with your Claude "
              "subscription (the claude.ai account, not a Console/API account), then try again.")

# Where pipeline notices go (the GUI points this at its log window).
on_notice: Callable[[str], None] = lambda msg: print(msg, file=sys.stderr)  # noqa: E731
_active_model: str | None = None  # set when we had to fall back from config.MODEL
_model_lock = threading.Lock()


def current_model() -> str:
    return _active_model or config.MODEL


class ClaudeError(RuntimeError):
    pass


class UsageLimitError(ClaudeError):
    """Subscription limit hit - stop the run; everything so far is on disk, resume later."""


class _TransientError(ClaudeError):
    pass


class _ModelUnavailableError(ClaudeError):
    pass


def _classify(msg: str, status=None) -> ClaudeError:
    if _USAGE_LIMIT.search(msg):
        return UsageLimitError(f"Claude subscription limit: {msg[:500]}")
    if _MODEL_UNAVAILABLE.search(msg):
        return _ModelUnavailableError(msg[:500])
    if _NOT_LOGGED_IN.search(msg):
        return ClaudeError(f"{LOGIN_HELP} (Claude Code said: {msg[:300]})")
    if _TRANSIENT.search(msg) or status in (429, 500, 502, 503, 529):
        return _TransientError(msg[:2000])
    return ClaudeError(msg[:2000])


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


def run_claude(prompt: str, **kwargs) -> dict:
    """Run one stateless headless Claude Code call and return the parsed JSON envelope.

    Transient failures (rate limiting from many parallel calls, network blips) are retried with
    backoff; a subscription usage limit raises UsageLimitError immediately.
    """
    delays = list(RETRY_DELAYS_S)
    while True:
        model = current_model()
        try:
            return _run_claude_once(prompt, model=model, **kwargs)
        except _ModelUnavailableError as e:
            if not _fall_back_from(model):
                raise ClaudeError(
                    f"Claude Code can't use the model '{model}' with your account. Set the "
                    f"PIPELINE_MODEL environment variable to a model your plan includes "
                    f"(e.g. sonnet). Claude Code said: {e}") from e
        except _TransientError as e:
            if not delays:
                raise ClaudeError(f"Claude kept failing after retries: {e}") from e
            time.sleep(delays.pop(0))


def _fall_back_from(model: str) -> bool:
    """Switch all further calls to FALLBACK_MODEL. False if there is nothing to fall back to."""
    global _active_model
    if model == config.FALLBACK_MODEL:
        return False
    with _model_lock:
        if _active_model != config.FALLBACK_MODEL:
            _active_model = config.FALLBACK_MODEL
            on_notice(f"Note: your Claude plan can't use '{model}' - switching to "
                      f"'{config.FALLBACK_MODEL}' for the rest of this run.")
    return True


# Options this pipeline passes to `claude` that must exist in the installed version.
REQUIRED_CLI_OPTIONS = ("--json-schema", "--strict-mcp-config", "--setting-sources", "--tools",
                        "--no-session-persistence", "--allowedTools", "--output-format")
_cli_check: tuple[bool, str | None] = (False, None)


def check_claude_cli() -> str | None:
    """Return None if Claude Code is installed and new enough, else a message for the user."""
    global _cli_check
    if _cli_check[0]:
        return _cli_check[1]
    exe = config.find_claude()
    problem = None
    if not exe:
        problem = ("Claude Code CLI not found. Install it (https://claude.com/claude-code), run "
                   "`claude` once and log in with your Claude subscription, or set CLAUDE_BIN to "
                   "the claude executable.")
    else:
        try:
            help_text = subprocess.run([exe, "--help"], capture_output=True, text=True,
                                       encoding="utf-8", errors="replace", timeout=60).stdout
            version = subprocess.run([exe, "--version"], capture_output=True, text=True,
                                     encoding="utf-8", errors="replace", timeout=60).stdout.strip()
        except (OSError, subprocess.TimeoutExpired) as e:
            problem = f"Could not run Claude Code at {exe}: {e}"
        else:
            missing = [o for o in REQUIRED_CLI_OPTIONS if o not in help_text]
            if missing:
                problem = (f"Your Claude Code ({version or 'unknown version'}) is too old for this "
                           f"pipeline - it lacks {', '.join(missing)}. Update it (`claude update`, "
                           "or update the VS Code extension) and try again.")
    _cli_check = (True, problem)
    return problem


def _run_claude_once(
    prompt: str,
    *,
    system: str,
    cwd: Path,
    tools: list[str] | None = None,
    json_schema: dict | None = None,
    max_turns: int = 4,
    stage: str = "other",
    model: str | None = None,
) -> dict:
    tools = tools or []
    with tempfile.NamedTemporaryFile(
        "w", suffix=".md", delete=False, encoding="utf-8"
    ) as sp:
        sp.write(system)
        system_file = sp.name
    cmd = [
        _claude_bin(), "-p",
        "--output-format", "json",
        "--model", model or current_model(),
        "--system-prompt-file", system_file,
        "--tools", ",".join(tools),
        "--max-turns", str(max_turns),
        "--no-session-persistence",
        # Isolation: don't load the user's MCP connectors (their tool definitions added ~15k
        # tokens to EVERY call) or their hooks/settings - the pipeline needs none of them.
        "--strict-mcp-config",
        "--setting-sources", "",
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
        raise _TransientError(f"claude -p timed out after {config.CLAUDE_TIMEOUT_S}s") from e
    finally:
        os.unlink(system_file)

    try:
        env = json.loads(proc.stdout)
    except json.JSONDecodeError:
        msg = (proc.stderr or proc.stdout or "").strip()[-2000:]
        raise _classify(f"claude -p failed (exit {proc.returncode}): {msg}")

    usage.record(cwd, stage, env)  # failed calls count against your limits too
    if env.get("is_error") or env.get("subtype") != "success":
        msg = str(env.get("result") or env.get("subtype") or env)
        raise _classify(f"Claude returned an error ({env.get('subtype')}): {msg}",
                        env.get("api_error_status"))
    return env


def ask_model(
    prompt: str, model_cls: type[T], *, system: str, cwd: Path,
    tools: list[str] | None = None, max_turns: int = 6, stage: str = "other",
) -> T:
    """Structured output: Claude Code enforces the JSON schema; Pydantic re-validates."""
    schema = model_cls.model_json_schema()
    last_err: Exception | None = None
    for _ in range(2):
        env = run_claude(
            prompt, system=system, cwd=cwd, tools=tools, json_schema=schema, max_turns=max_turns,
            stage=stage,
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


def ask_code(prompt: str, *, system: str, cwd: Path, stage: str = "codegen") -> str:
    """Ask for a single Python file; returns the contents of the (last) fenced block."""
    env = run_claude(prompt, system=system, cwd=cwd, tools=[], max_turns=2, stage=stage)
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
