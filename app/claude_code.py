"""AI backend that runs your local Claude Code CLI in headless mode (`claude -p`).

This uses whatever login your Claude Code has, e.g. your Claude Pro/Max subscription.
Requests count against that subscription's usage limits instead of API billing.

Notes:
- `--bare` must NOT be used: it disables OAuth, so only API keys would work.
- ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN are removed from the child environment, so a
  key that happens to be set never silently switches billing away from the subscription.
- For servers and Docker, create a long-lived token with `claude setup-token` and set
  it as CLAUDE_CODE_OAUTH_TOKEN (Settings → "Claude Code OAuth token").
- The CLI runs in an empty working directory with only WebSearch/WebFetch (research)
  or no tools at all, so it can't touch files or run commands.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from pathlib import Path
from typing import Optional

from .config import env, get_setting

log = logging.getLogger("shopper.claude_code")

_sem = asyncio.Semaphore(2)  # at most two CLI processes at a time
WEB_TOOLS = ["WebSearch", "WebFetch"]
STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
             "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
LIMIT_MARKERS = ("usage limit", "rate limit", "limit reached", "limit will reset", "out of extra usage")
AUTH_MARKERS = ("not logged in", "invalid api key", "please run /login", "failed to authenticate", "authentication",
                "invalid bearer token", "oauth token")


class ClaudeCodeError(Exception):
    pass


def binary() -> Optional[str]:
    path = get_setting("claude_code_path") or "claude"
    return shutil.which(path) or (path if os.path.isfile(path) and os.access(path, os.X_OK) else None)


def workdir() -> Path:
    """Empty directory for the CLI, so no project CLAUDE.md or settings get picked up."""
    if env.database_url.startswith("sqlite:///"):
        base = Path(env.database_url.removeprefix("sqlite:///")).resolve().parent
    else:
        base = Path("data").resolve()
    d = base / "claude-workdir"
    d.mkdir(parents=True, exist_ok=True)
    return d


def build_command(exe: str, system: str, model: str, web: bool) -> list[str]:
    cmd = [exe, "-p", "--output-format", "json", "--no-session-persistence",
           "--permission-prompts", "none", "--system-prompt", system]
    if model:
        cmd += ["--model", model]
    if web:
        cmd += ["--tools", ",".join(WEB_TOOLS), "--allowedTools", *WEB_TOOLS]
    else:
        cmd += ["--tools", ""]
    return cmd


def child_env() -> dict[str, str]:
    e = {k: v for k, v in os.environ.items() if k not in STRIP_ENV}
    token = get_setting("claude_code_oauth_token")
    if token:
        e["CLAUDE_CODE_OAUTH_TOKEN"] = token
    return e


def parse_output(stdout: str, stderr: str, returncode: int) -> str:
    text = stdout.strip()
    data = None
    if text:
        # --output-format json prints one JSON object; tolerate log lines before it
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    data = json.loads(line)
                    break
                except ValueError:
                    continue
        if data is None:
            try:
                data = json.loads(text)
            except ValueError:
                data = None
    if isinstance(data, dict) and not data.get("is_error") and data.get("subtype", "success") == "success" \
            and isinstance(data.get("result"), str):
        return data["result"]
    detail = ""
    if isinstance(data, dict):
        detail = str(data.get("result") or data.get("error") or data.get("subtype") or "")
    detail = (detail or stderr.strip() or text or f"exit code {returncode}")[:500]
    low = detail.lower()
    status = data.get("api_error_status") if isinstance(data, dict) else None
    if status == 429 or any(m in low for m in LIMIT_MARKERS):
        raise ClaudeCodeError(f"Claude subscription usage limit reached: {detail}")
    if status in (401, 403) or any(m in low for m in AUTH_MARKERS):
        raise ClaudeCodeError("Claude Code is not logged in. Run `claude` once and log in with your Claude account, "
                              f"or set a token from `claude setup-token` in Settings. ({detail})")
    raise ClaudeCodeError(f"Claude Code failed: {detail}")


def flatten(turns: list[dict]) -> str:
    """One prompt for `claude -p`. A multi-turn conversation keeps who said what."""
    if len(turns) <= 1:
        return "\n\n".join(m["content"] for m in turns)
    label = {"user": "User", "assistant": "Assistant"}
    body = "\n\n".join(f"{label.get(m['role'], m['role'].title())}: {m['content']}" for m in turns[:-1])
    return (f"<conversation_so_far>\n{body}\n</conversation_so_far>\n\n"
            f"Reply to the user's latest message:\n{turns[-1]['content']}")


async def complete(messages: list[dict], *, model: str, web: bool = False, timeout: float = 900) -> str:
    exe = binary()
    if not exe:
        raise ClaudeCodeError(f"Claude Code CLI not found ('{get_setting('claude_code_path') or 'claude'}'). "
                              "Install it (https://claude.com/claude-code) or set its path in Settings.")
    system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system") or \
        "You are a helpful assistant. Answer directly."
    prompt = flatten([m for m in messages if m.get("role") != "system"])
    cmd = build_command(exe, system, model, web)
    async with _sem:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, cwd=str(workdir()), env=child_env())
        try:
            out, err = await asyncio.wait_for(proc.communicate(prompt.encode("utf-8")), timeout)
        except asyncio.TimeoutError as e:
            proc.kill()
            await proc.wait()
            raise ClaudeCodeError(f"Claude Code did not answer within {int(timeout)} s") from e
    return parse_output(out.decode("utf-8", "replace"), err.decode("utf-8", "replace"), proc.returncode or 0)
