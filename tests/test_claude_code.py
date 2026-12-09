"""Claude Code (subscription) backend, tested against a fake `claude` executable."""
import json
import os
import stat
import sys

import pytest

import app.ai as ai
import app.claude_code as cc
from app.config import get_setting as real_get_setting

FAKE = """#!{python}
import json, os, sys
rec = {{"argv": sys.argv[1:], "stdin": sys.stdin.read(), "cwd": os.getcwd(),
        "api_key": os.environ.get("ANTHROPIC_API_KEY"), "token": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")}}
open({log!r}, "w").write(json.dumps(rec))
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "ok":
    print(json.dumps({{"type": "result", "subtype": "success", "is_error": False,
                      "result": '{{"candidates": [{{"title": "Sony WH-1000XM5"}}]}}', "total_cost_usd": 0.1}}))
elif mode == "limit":
    print(json.dumps({{"type": "result", "subtype": "success", "is_error": True,
                      "result": "Claude AI usage limit reached|1765400000"}}))
elif mode == "auth":
    print("Invalid API key · Please run /login", file=sys.stderr); sys.exit(1)
"""


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    log = tmp_path / "call.json"
    exe = tmp_path / "claude"
    exe.write_text(FAKE.format(python=sys.executable, log=str(log)))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    settings = {"ai_provider": "claude_code", "claude_code_path": str(exe), "claude_code_model": "sonnet",
                "claude_code_cheap_model": "haiku", "claude_code_background": True,
                "claude_code_oauth_token": "tok-123", "ai_web_search": True}
    fake = lambda k: settings[k] if k in settings else real_get_setting(k)  # noqa: E731
    monkeypatch.setattr(cc, "get_setting", fake)
    monkeypatch.setattr(ai, "get_setting", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    return settings, log


async def test_research_call(fake_claude):
    settings, log = fake_claude
    assert ai.is_configured() and ai.is_configured(cheap=True)
    reply = await ai.chat([{"role": "system", "content": "SYS"}, {"role": "user", "content": "find headphones"}], web=True)
    assert json.loads(reply)["candidates"][0]["title"] == "Sony WH-1000XM5"
    rec = json.loads(log.read_text())
    argv = rec["argv"]
    assert argv[:2] == ["-p", "--output-format"] and "--bare" not in argv
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert argv[argv.index("--system-prompt") + 1] == "SYS"
    assert argv[argv.index("--tools") + 1] == "WebSearch,WebFetch"
    assert argv[argv.index("--permission-prompts") + 1] == "none"
    assert rec["stdin"] == "find headphones"
    assert rec["api_key"] is None and rec["token"] == "tok-123"   # subscription, never API billing
    assert rec["cwd"].endswith("claude-workdir") and os.listdir(rec["cwd"]) == []


async def test_cheap_call_has_no_tools(fake_claude):
    _, log = fake_claude
    await ai.chat([{"role": "user", "content": "x"}], cheap=True)
    argv = json.loads(log.read_text())["argv"]
    assert argv[argv.index("--model") + 1] == "haiku" and argv[argv.index("--tools") + 1] == ""


async def test_background_switch(fake_claude):
    settings, _ = fake_claude
    settings["claude_code_background"] = False
    assert ai.is_configured() and not ai.is_configured(cheap=True)
    assert await ai.filter_listings("x", [object()]) is None   # falls back to keyword matching


@pytest.mark.parametrize("mode,msg", [("limit", "usage limit reached"), ("auth", "not logged in")])
async def test_errors(fake_claude, monkeypatch, mode, msg):
    monkeypatch.setenv("FAKE_MODE", mode)
    with pytest.raises(ai.AIError, match=msg):
        await ai.chat([{"role": "user", "content": "x"}])


def test_missing_binary(fake_claude):
    settings, _ = fake_claude
    settings["claude_code_path"] = "/nonexistent/claude"
    assert not ai.is_configured()


def test_real_cli_auth_error_shape():
    # captured from Claude Code 2.1.340 run with an invalid token
    out = json.dumps({"type": "result", "subtype": "success", "is_error": True, "api_error_status": 401,
                      "result": "Failed to authenticate. API Error: 401 Invalid bearer token"})
    with pytest.raises(cc.ClaudeCodeError, match="not logged in"):
        cc.parse_output(out, "", 1)
    with pytest.raises(cc.ClaudeCodeError, match="usage limit"):
        cc.parse_output(json.dumps({"is_error": True, "api_error_status": 429, "result": "API Error: 429"}), "", 1)
    assert cc.parse_output(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "hi"}), "", 0) == "hi"
