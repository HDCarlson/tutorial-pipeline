import json
import subprocess

import pytest

from pipeline import config, llm


def _ok():
    return {"type": "result", "subtype": "success", "is_error": False, "result": "fine",
            "usage": {}, "total_cost_usd": 0.0}


def _err(text, status=None):
    return {"type": "result", "subtype": "success", "is_error": True, "result": text,
            "api_error_status": status, "usage": {}, "total_cost_usd": 0.0}


@pytest.fixture()
def fake_claude(monkeypatch):
    """Replace the claude subprocess; returns (replies list to fill, list of --model values used)."""
    replies, models = [], []
    monkeypatch.setattr(llm, "_claude_bin", lambda: "claude")
    monkeypatch.setattr(llm, "_active_model", None)
    notices = []
    monkeypatch.setattr(llm, "on_notice", notices.append)

    def fake_run(cmd, **kw):
        models.append(cmd[cmd.index("--model") + 1])
        return subprocess.CompletedProcess(cmd, 1, stdout=json.dumps(replies.pop(0)), stderr="")

    monkeypatch.setattr(llm.subprocess, "run", fake_run)
    return replies, models, notices


NO_ACCESS = ("There's an issue with the selected model (opus). It may not exist or you may not "
             "have access to it.")


def test_default_model_is_sonnet(monkeypatch):
    monkeypatch.delenv("PIPELINE_MODEL", raising=False)
    import importlib
    assert importlib.reload(config).MODEL == "sonnet"


def test_falls_back_to_sonnet_when_plan_lacks_model(tmp_path, monkeypatch, fake_claude):
    replies, models, notices = fake_claude
    monkeypatch.setattr(config, "MODEL", "opus")
    replies += [_err(NO_ACCESS, 404), _ok(), _ok()]
    llm.run_claude("hi", system="s", cwd=tmp_path)
    llm.run_claude("again", system="s", cwd=tmp_path)
    assert models == ["opus", "sonnet", "sonnet"]  # switched once, stays switched
    assert len(notices) == 1 and "switching to 'sonnet'" in notices[0]


def test_clear_error_when_fallback_model_also_unavailable(tmp_path, monkeypatch, fake_claude):
    replies, models, _ = fake_claude
    monkeypatch.setattr(config, "MODEL", "sonnet")
    replies += [_err(NO_ACCESS.replace("opus", "sonnet"), 404)]
    with pytest.raises(llm.ClaudeError, match="PIPELINE_MODEL"):
        llm.run_claude("hi", system="s", cwd=tmp_path)


def test_not_logged_in_message(tmp_path, fake_claude):
    replies, _, _ = fake_claude
    replies += [_err("Invalid API key · Please run /login", 401)]
    with pytest.raises(llm.ClaudeError, match="not logged in"):
        llm.run_claude("hi", system="s", cwd=tmp_path)


def test_cli_version_check(monkeypatch):
    monkeypatch.setattr(config, "find_claude", lambda: "claude")

    def fake_run(cmd, **kw):
        out = "1.0.0 (Claude Code)" if "--version" in cmd else "--output-format --tools --allowedTools"
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr(llm.subprocess, "run", fake_run)
    monkeypatch.setattr(llm, "_cli_check", (False, None))
    problem = llm.check_claude_cli()
    assert problem and "too old" in problem and "--json-schema" in problem and "1.0.0" in problem

    monkeypatch.setattr(config, "find_claude", lambda: None)
    monkeypatch.setattr(llm, "_cli_check", (False, None))
    assert "not found" in llm.check_claude_cli()


def test_output_dir_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPELINE_OUTPUT_DIR", str(tmp_path / "vids"))
    assert config._default_output_dir() == (tmp_path / "vids").resolve()
    monkeypatch.delenv("PIPELINE_OUTPUT_DIR")
    assert config._default_output_dir() == config.ROOT / "output"  # source checkout
