"""Shadow's reply drafter on the Claude Agent SDK, served as a chat agent for the RL platform.

POST /chat {"message", "session_id"} -> {"reply"}. Each session_id is one conversation.
"""

import asyncio
import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, SdkMcpTool, create_sdk_mcp_server, query

import tools

MODEL = os.environ.get("ASSISTANT_MODEL", "claude-opus-5-5")
PROMPT = (Path(__file__).parent / "prompt.md").read_text()
S, I = {"type": "string"}, {"type": "integer"}
# Written out, not read from the functions: the RL world may swap those for wrappers with no signature.
SPECS = {
    "slack_thread": ("Read a Slack thread (channel id, thread ts): every message.", {"channel": S, "thread_ts": S}, ["channel", "thread_ts"]),
    "github_pr": ("Read a GitHub pull request: title, state, body, files. repo is owner/name.", {"repo": S, "number": I}, ["repo", "number"]),
    "github_commits": ("List recent commits in a repo (owner/name), optionally only those touching path.", {"repo": S, "path": S, "days": I}, ["repo"]),
    "github_search": ("Find PRs and commits whose title, body or message has all the query words; optionally in one repo (owner/name).", {"query": S, "repo": S}, ["query"]),
    "claude_sessions": ("Search Nosang's Claude Code sessions for all query words; newest first, with snippets.", {"query": S, "limit": I}, ["query"]),
    "post_reply": ("Post the approved reply in the thread as Nosang. Call only after he says yes.", {"channel": S, "thread_ts": S, "text": S}, ["channel", "thread_ts", "text"]),
}
_locks: dict[str, threading.Lock] = {}


def sdk_tool(name: str) -> SdkMcpTool:
    description, properties, required = SPECS[name]

    async def handler(args: dict) -> dict:
        # checked here too: the world's post_reply replaces ours, guards and all
        if name == "post_reply" and (refused := tools._refusal(str(args.get("text", "")))):
            return {"is_error": True, "content": [{"type": "text", "text": refused}]}
        try:
            # looked up on each call: the RL world swaps the module's function for its own
            text = await asyncio.to_thread(getattr(tools, name), **args)
        except Exception as e:
            return {"is_error": True, "content": [{"type": "text", "text": tools._clean(f"{name} failed: {type(e).__name__}: {e}")}]}
        return {"content": [{"type": "text", "text": tools._clean(str(text))}]}

    return SdkMcpTool(name, description, {"type": "object", "properties": properties, "required": required}, handler)


def _started(sid: str) -> bool:
    """The CLI writes a session's transcript as soon as it starts, even if that turn then fails."""
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    return any(root.glob(f"*/{sid}.jsonl"))


async def reply(message: str, chat_id: str) -> str:
    sid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"shadow-rl/{chat_id}"))
    options = ClaudeAgentOptions(
        model=MODEL,
        system_prompt=PROMPT,
        tools=[],
        allowed_tools=[f"mcp__shadow__{n}" for n in tools.NAMES],
        mcp_servers={"shadow": create_sdk_mcp_server("shadow", tools=[sdk_tool(n) for n in tools.NAMES])},
        strict_mcp_config=True,
        setting_sources=[],
        permission_mode="dontAsk",
        max_turns=20,
        **({"resume": sid} if _started(sid) else {"session_id": sid}),
    )
    result = None
    async for m in query(prompt=message, options=options):
        if isinstance(m, ResultMessage):
            result = m
    if result is None or result.is_error:
        raise RuntimeError(f"the agent did not finish: {getattr(result, 'subtype', 'no result')}")
    return tools._clean(result.result or "")


class Chat(BaseHTTPRequestHandler):
    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        # the platform's readiness probe
        if self.path == "/health":
            return self._send(200, {"ok": True})
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        if self.path != "/chat":
            return self._send(404, {"error": "not found"})
        try:
            body = json.loads(self.rfile.read(max(0, int(self.headers.get("Content-Length") or 0))))
            message, chat_id = str(body["message"]), str(body["session_id"] or "")
            if not chat_id:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return self._send(400, {"error": "send JSON with a message and a session_id"})
        try:
            # one turn at a time per chat: a client retry must not run beside the first try
            with _locks.setdefault(chat_id, threading.Lock()):
                text = asyncio.run(reply(message, chat_id))
        except Exception as e:
            return self._send(500, {"error": tools._clean(f"{type(e).__name__}: {e}")})
        self._send(200, {"reply": text})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8000"))), Chat).serve_forever()
