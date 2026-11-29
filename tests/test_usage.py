import json
import subprocess

import pytest

from pipeline import llm, usage


def _env(inp=100, write=1000, read=5000, out=800, cost=0.25, ok=True):
    return {
        "type": "result", "subtype": "success", "is_error": not ok,
        "result": "done" if ok else "API Error: something broke",
        "usage": {"input_tokens": inp, "cache_creation_input_tokens": write,
                  "cache_read_input_tokens": read, "output_tokens": out},
        "modelUsage": {"claude-opus-5-5": {}}, "total_cost_usd": cost, "duration_ms": 12300,
    }


def test_record_summary_marker_and_stages(tmp_path):
    usage.record(tmp_path, "draft", _env())
    mark = usage.marker(tmp_path)
    usage.record(tmp_path, "codegen", _env(out=2000, cost=0.5))
    usage.record(tmp_path, "codegen", _env(out=1000, cost=0.5))
    usage.record(tmp_path, "fix", _env(ok=False))

    total = usage.summary(tmp_path)
    assert total.calls == 4 and total.failed == 1
    assert total.total_input == 4 * 6100
    assert total.output_tokens == 800 + 2000 + 1000 + 800
    assert total.cost_usd == pytest.approx(1.5)
    assert total.models == {"claude-opus-5-5"}

    step = usage.summary(tmp_path, since=mark)
    assert step.calls == 3
    assert list(usage.by_stage(tmp_path)) == ["draft", "codegen", "fix"]
    assert usage.by_stage(tmp_path)["codegen"].calls == 2
    assert "4 Claude call(s) (1 failed)" in total.long()
    assert usage.fmt_tokens(1234) == "1.2k" and usage.fmt_tokens(2_500_000) == "2.50M"


def test_empty_project(tmp_path):
    assert usage.summary(tmp_path).calls == 0
    assert usage.summary(tmp_path).short() == "-"
    assert usage.marker(tmp_path) == 0


def test_llm_records_every_call_even_failures(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "_claude_bin", lambda: "claude")
    replies = [_env(out=50), _env(ok=False)]
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(replies.pop(0)), stderr="")

    monkeypatch.setattr(llm.subprocess, "run", fake_run)
    llm.run_claude("hi", system="s", cwd=tmp_path, stage="draft")
    with pytest.raises(llm.ClaudeError):
        llm.run_claude("hi", system="s", cwd=tmp_path, stage="fix")
    recs = usage.load(tmp_path)
    assert [r["stage"] for r in recs] == ["draft", "fix"]
    assert [r["ok"] for r in recs] == [True, False]
    # isolation flags: no user MCP connectors / settings in pipeline calls
    assert "--strict-mcp-config" in seen[0] and "--setting-sources" in seen[0]
