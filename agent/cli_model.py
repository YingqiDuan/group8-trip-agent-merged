"""Claude through the `claude` CLI, with the same calls as ChatAnthropic in agent/graph.py (test use).

Used when MODEL_BACKEND=cli: no API key is needed, the CLI's own login is used. The real graph, MCP
servers, approval gate, validator and guard all run unchanged. Native tool calling is not available
through the CLI, so tools are described in the system prompt and the model answers with lines
    TOOL_CALL {"name": "...", "args": {...}}
which are parsed into normal LangChain tool calls. The conversation (traveler messages with the state
block, earlier replies, tool calls and tool results) is sent as one transcript per call.
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

from langchain_core.messages import AIMessage

from .text import message_text

PROTOCOL = """

<tool_protocol> You can call these tools: {tools}
To call tools, write one line per call, exactly: TOOL_CALL {{"name": "<tool name>", "args": {{...}}}}
You may write your <analysis> block first; write nothing else in a turn that calls tools. Results come back in
the next message. When you have what you need, write the reply to the traveler with no TOOL_CALL lines. </tool_protocol>"""
NO_TOOLS = "\n\n<tool_protocol> Tools are not available for this reply. Answer the traveler now. </tool_protocol>"
CALL = re.compile(r"^\s*`*TOOL_CALL\s*(\{.*\})\s*`*\s*$", re.M)


def _schema(t):
    args = getattr(t, "args", None) or {}
    props = {k: (v.get("type") or v.get("anyOf") or "any") for k, v in args.items()} if isinstance(args, dict) else {}
    desc = " ".join((getattr(t, "description", "") or "").split())[:300]
    return f'\n- {t.name}{json.dumps(props, separators=(",", ":"), default=str)}: {desc}'


def transcript(messages):
    system, parts = "", []
    for m in messages:
        kind = getattr(m, "type", "")
        text = message_text(m)
        if kind == "system":
            system = text
        elif kind == "human":
            parts.append(f"[MESSAGE]\n{text}")
        elif kind == "ai":
            calls = "".join(f'\nTOOL_CALL {json.dumps({"name": c["name"], "args": c.get("args", {})})}'
                            for c in (getattr(m, "tool_calls", None) or []))
            parts.append(f"[YOUR EARLIER TURN]\n{text}{calls}")
        elif kind == "tool":
            status = " (error)" if getattr(m, "status", "success") == "error" else ""
            parts.append(f"[TOOL RESULT{status}]\n{text[:6000]}")
    return system, "\n\n".join(parts)


def _claude_cmd():
    """The claude CLI as an argv prefix. On Windows npm installs a claude.cmd shim; running it goes
    through cmd.exe, which mangles long multi-line arguments, so call node with cli.js directly."""
    path = shutil.which("claude")
    if path and path.lower().endswith((".cmd", ".bat")):
        cli_js = Path(path).parent / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js"
        node = shutil.which("node")
        if cli_js.exists() and node:
            return [node, str(cli_js)]
    return [path or "claude"]


def _cli_env():
    # Use the CLI's own login (e.g. a Claude seat), not an API key the app may have loaded from .env.
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)
    env.pop("GEMINI_API_KEY", None)
    return env


def run_cli(system, user, model, timeout=300, max_retries=2):
    cmd = _claude_cmd() + ["-p", "--model", model, "--system-prompt", system, "--tools", "", "--setting-sources", "",
                           "--no-session-persistence", "--output-format", "json"]
    err = ""
    for _ in range(1 + max(0, max_retries)):
        try:
            p = subprocess.run(cmd, input=user, capture_output=True, text=True, encoding="utf-8",
                               timeout=timeout, env=_cli_env())
            return json.loads(p.stdout)["result"]
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
    raise RuntimeError(f"claude CLI failed: {err}")


class TextToolBinding:
    def __init__(self, client, tools, tool_choice):
        self.client, self.tools = client, tools
        self.allow = not (isinstance(tool_choice, dict) and tool_choice.get("type") == "none")

    async def ainvoke(self, messages):
        system, convo = transcript(messages)
        system += PROTOCOL.format(tools="".join(_schema(t) for t in self.tools)) if self.allow else NO_TOOLS
        out = await self.client.generate(system, convo)
        calls = []
        if self.allow:
            for raw in CALL.findall(out):
                try:
                    c = json.loads(raw)
                    calls.append({"name": c["name"], "args": c.get("args") or {}, "id": "toolu_" + uuid.uuid4().hex[:12],
                                  "type": "tool_call"})
                except (json.JSONDecodeError, KeyError, TypeError):
                    continue
        text = CALL.sub("", out).strip()
        return AIMessage(content=text, tool_calls=calls, id="reply-" + uuid.uuid4().hex[:12],
                         usage_metadata=getattr(self.client, "usage_metadata", None))


class CLIChat:
    def __init__(self, model="claude-sonnet-5-5", timeout=300, max_retries=2, **_):
        self.model = model
        self.timeout, self.max_retries = timeout, max_retries

    async def generate(self, system, convo):
        return await asyncio.to_thread(run_cli, system, convo, self.model, self.timeout, self.max_retries)

    def bind_tools(self, tools, tool_choice=None):
        return TextToolBinding(self, tools, tool_choice)

    async def ainvoke(self, messages):   # unbound = the router call
        system, convo = transcript(messages)
        out = await self.generate(system or "Follow the instructions in the message.", convo)
        return AIMessage(content=out, id="cli-" + uuid.uuid4().hex[:12])
