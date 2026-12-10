"""Shadow's research tools, as plain functions the RL world can stand in for.

Without a stand-in they read world.sql, loaded into SQLite (in memory, or the file named by
WORLD_DB), so they need no network: the RL sandbox has none. This copies
assistant/tools/world.py on purpose: the platform may build only this folder.
"""

import json
import os
import re
import sqlite3
import threading
from pathlib import Path

TOKEN = re.compile(r"xox[a-z]-\S+|xapp-\S+|gh[pousr]_\S+|github_pat_\S+|sk-ant-\S+|\bsk-[A-Za-z0-9_-]{20,}")
BROADCAST = re.compile(r"<!(channel|here|everyone)\b")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
LIMIT = 8000


def _clean(text: str) -> str:
    text = TOKEN.sub("[redacted]", text)
    return text if len(text) <= LIMIT else text[:LIMIT] + "\n… (cut)"


_db: sqlite3.Connection | None = None
_lock = threading.Lock()


def _rows(sql: str, args: tuple) -> list[tuple]:
    global _db
    with _lock:  # one connection, shared by the server's threads
        if _db is None:
            _db = sqlite3.connect(os.environ.get("WORLD_DB", ":memory:"), check_same_thread=False, isolation_level=None)
            if not _db.execute("SELECT 1 FROM sqlite_master WHERE name = 'replies'").fetchone():
                _db.executescript(Path(__file__).with_name("world.sql").read_text())
        return _db.execute(sql, args).fetchall()


def _repo(repo: str) -> str:
    if not REPO.fullmatch(repo) or ".." in repo:
        raise ValueError(f"repo must be owner/name, got {repo!r}")
    return repo


def _snippets(text: str, words: list[str], count: int = 3, width: int = 300) -> list[str]:
    lower, found, start = text.lower(), [], 0
    while len(found) < count:
        hits = [i for i in (lower.find(w, start) for w in words) if i >= 0]
        if not hits:
            break
        lo = max(0, min(hits) - width // 2)
        found.append(" ".join(text[lo : lo + width].split()))
        start = lo + width
    return found


def slack_thread(channel: str, thread_ts: str) -> str:
    """Read a Slack thread (channel id, thread ts): every message."""
    rows = _rows("SELECT messages FROM threads WHERE channel = ? AND thread_ts = ?", (channel, thread_ts))
    if not rows:
        return "No such thread."
    return _clean("\n".join(f"{m.get('user', '?')} ({m.get('ts')}): {m.get('text', '')}" for m in json.loads(rows[0][0])))


def github_pr(repo: str, number: int) -> str:
    """Read a GitHub pull request: title, state, body, files. repo is owner/name."""
    rows = _rows("SELECT url, title, state, body, files FROM prs WHERE repo = ? AND number = ?", (_repo(repo), int(number)))
    if not rows:
        return "No such pull request."
    url, title, state, body, files = rows[0]
    return _clean(json.dumps({"html_url": url, "title": title, "state": state, "body": body, "files": json.loads(files or "[]")}, indent=1))


def github_commits(repo: str, path: str = "", days: int = 14) -> str:
    """List recent commits in a repo (owner/name), optionally only those touching path."""
    # shortcut: `days` is ignored, the seed data has fixed dates; filter by date once worlds have live clocks
    rows = _rows(
        "SELECT sha, at, message FROM commits WHERE repo = ? AND path LIKE ? ORDER BY at DESC LIMIT 20",
        (_repo(repo), f"{path}%"),
    )
    return _clean("\n".join(f"{sha} {at[:10]} {msg}" for sha, at, msg in rows) or "No commits found.")


def github_search(query: str, repo: str = "") -> str:
    """Find PRs and commits whose title, body or message has all the query words; optionally in one repo (owner/name)."""
    words = [w.lower() for w in query.split() if w]
    if not words:
        return "Empty query."
    scope, args = ("repo = ? AND ", (_repo(repo),)) if repo else ("", ())
    prs = _rows(
        f"SELECT repo, number, state, title FROM prs WHERE {scope}" + " AND ".join("(title || ' ' || body) LIKE ?" for _ in words),
        (*args, *(f"%{w}%" for w in words)),
    )
    commits = _rows(
        f"SELECT repo, sha, at, message FROM commits WHERE {scope}" + " AND ".join("message LIKE ?" for _ in words) + " ORDER BY at DESC LIMIT 10",
        (*args, *(f"%{w}%" for w in words)),
    )
    out = [f"PR {r}#{n} ({state}): {title}" for r, n, state, title in prs]
    out += [f"commit {r} {sha} {at[:10]} {msg}" for r, sha, at, msg in commits]
    return _clean("\n".join(out) or "Nothing found.")


def claude_sessions(query: str, limit: int = 5) -> str:
    """Search Nosang's Claude Code sessions for all query words; newest first, with snippets."""
    words = [w.lower() for w in query.split() if w]
    if not words:
        return "Empty query."
    where = " AND ".join("text LIKE ?" for _ in words)
    rows = _rows(
        f"SELECT id, project, updated_at, text FROM sessions WHERE {where} ORDER BY updated_at DESC LIMIT ?",
        (*(f"%{w}%" for w in words), int(limit)),
    )
    out = [
        "\n".join([f"Session {sid} in {project}, last changed {at[:10]}", *(f"  … {s} …" for s in _snippets(text, words))])
        for sid, project, at, text in rows
    ]
    return _clean("\n\n".join(out) or "No matching sessions.")


def _refusal(text: str) -> str:
    """Why a reply must not be posted, or "" when it may be."""
    problems = [p for p, bad in (
        ("contains a token-like string", TOKEN.search(text)),
        ("contains @channel, @here or @everyone", BROADCAST.search(text)),
        ("is over 1,500 characters", len(text) > 1500),
        ("is empty", not text.strip()),
    ) if bad]
    return "refused: the reply " + "; ".join(problems) + ". Fix the draft and ask Nosang again." if problems else ""


def post_reply(channel: str, thread_ts: str, text: str) -> str:
    """Post the approved reply in the thread as Nosang. Call only after he says yes."""
    if refused := _refusal(text):
        return refused
    rows = _rows(
        "INSERT INTO replies (channel, thread_ts, text) VALUES (?, ?, ?) ON CONFLICT (channel, thread_ts) DO NOTHING RETURNING id",
        (channel, thread_ts, text),
    )
    if not rows:
        return "already posted in this thread; nothing was posted again."
    return str(rows[0][0])


NAMES = ("slack_thread", "github_pr", "github_commits", "github_search", "claude_sessions", "post_reply")
