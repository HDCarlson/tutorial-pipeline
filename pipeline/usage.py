"""Claude usage tracking.

Every `claude -p` call appends one line to <project>/usage.jsonl with the token counts Claude Code
reports. Summaries answer "what did this step / this video / everything cost?".

Token counts are what your subscription limits are based on. `cost_usd` is Claude Code's estimate
of what the same tokens would cost at API list prices - you are NOT billed this on a subscription,
but it is a handy single number for comparing videos, models and settings.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

USAGE_FILE = "usage.jsonl"
_lock = threading.Lock()


def record(project_dir: Path, stage: str, envelope: dict) -> None:
    """Append one call's usage (from the `claude -p --output-format json` envelope)."""
    u = envelope.get("usage") or {}
    rec = {
        "ts": round(time.time(), 1),
        "stage": stage,
        "models": sorted((envelope.get("modelUsage") or {}).keys()),
        "input_tokens": int(u.get("input_tokens") or 0),
        "cache_write_tokens": int(u.get("cache_creation_input_tokens") or 0),
        "cache_read_tokens": int(u.get("cache_read_input_tokens") or 0),
        "output_tokens": int(u.get("output_tokens") or 0),
        "cost_usd": float(envelope.get("total_cost_usd") or 0.0),
        "duration_s": round((envelope.get("duration_ms") or 0) / 1000, 1),
        "ok": not envelope.get("is_error") and envelope.get("subtype") == "success",
    }
    with _lock:
        project_dir.mkdir(parents=True, exist_ok=True)
        with (project_dir / USAGE_FILE).open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")


def load(project_dir: Path, since: int = 0) -> list[dict]:
    """Records for a project, skipping the first `since` (see `marker`)."""
    path = project_dir / USAGE_FILE
    if not path.exists():
        return []
    out = []
    for line in path.read_text("utf-8").splitlines()[since:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return out


def marker(project_dir: Path) -> int:
    """Current record count - pass to load()/summary() later to get usage of just one step."""
    path = project_dir / USAGE_FILE
    return len(path.read_text("utf-8").splitlines()) if path.exists() else 0


def fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1000:
        return f"{n / 1000:.1f}k"
    return str(n)


@dataclass
class Usage:
    calls: int = 0
    failed: int = 0
    input_tokens: int = 0          # uncached input
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    duration_s: float = 0.0
    models: set[str] = field(default_factory=set)

    @classmethod
    def of(cls, records: list[dict]) -> "Usage":
        u = cls()
        for r in records:
            u.calls += 1
            u.failed += 0 if r.get("ok", True) else 1
            u.input_tokens += r.get("input_tokens", 0)
            u.cache_write_tokens += r.get("cache_write_tokens", 0)
            u.cache_read_tokens += r.get("cache_read_tokens", 0)
            u.output_tokens += r.get("output_tokens", 0)
            u.cost_usd += r.get("cost_usd", 0.0)
            u.duration_s += r.get("duration_s", 0.0)
            u.models.update(r.get("models", []))
        return u

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.calls + other.calls, self.failed + other.failed,
            self.input_tokens + other.input_tokens, self.cache_write_tokens + other.cache_write_tokens,
            self.cache_read_tokens + other.cache_read_tokens, self.output_tokens + other.output_tokens,
            self.cost_usd + other.cost_usd, self.duration_s + other.duration_s, self.models | other.models,
        )

    @property
    def total_input(self) -> int:
        return self.input_tokens + self.cache_write_tokens + self.cache_read_tokens

    @property
    def total_tokens(self) -> int:
        return self.total_input + self.output_tokens

    def short(self) -> str:
        return f"{fmt_tokens(self.total_tokens)} tokens" if self.calls else "-"

    def long(self) -> str:
        if not self.calls:
            return "no Claude calls recorded"
        failed = f" ({self.failed} failed)" if self.failed else ""
        return (f"{self.calls} Claude call(s){failed}: {fmt_tokens(self.total_input)} input tokens "
                f"({fmt_tokens(self.cache_read_tokens)} from cache) + {fmt_tokens(self.output_tokens)} "
                f"output tokens; ~${self.cost_usd:.2f} at API prices (not billed on a subscription)")


def summary(project_dir: Path, since: int = 0) -> Usage:
    return Usage.of(load(project_dir, since))


def by_stage(project_dir: Path) -> dict[str, Usage]:
    stages: dict[str, list[dict]] = {}
    for r in load(project_dir):
        stages.setdefault(r.get("stage", "other"), []).append(r)
    order = ["draft", "review", "revise", "codegen", "fix", "pacing"]
    return {s: Usage.of(stages[s]) for s in sorted(stages, key=lambda s: (order.index(s) if s in order else 9, s))}
