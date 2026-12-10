# Shadow's reply drafter, on the Claude Agent SDK

The part of Shadow (a Slack assistant) that drafts replies to Slack questions, built so the Future AGI RL platform can read and run it as a chat agent. All data here is made up.

- `app.py`: `POST /chat` with `{"message", "session_id"}` returns `{"reply"}`. Each `session_id` is one conversation. Port: `$PORT`, default 8000.
- `tools.py`: the six tools as plain functions (`slack_thread`, `github_pr`, `github_commits`, `github_search`, `claude_sessions`, `post_reply`). Without a stand-in they read `world.sql` (Slack threads, PRs, commits, Claude Code sessions) loaded into SQLite, so they need no network. In an RL run, the platform puts its own world in their place.
- `prompt.md`: research, draft a reply with sources, ask "Post this?", post only after a yes.

## Run it locally

```bash
pip install -r requirements.txt && python app.py
```

The world lives in memory and resets on restart; set `WORLD_DB=/path/world.sqlite` to keep it.

It needs Anthropic credentials in the environment (`ANTHROPIC_API_KEY`, or `ANTHROPIC_BASE_URL` for a proxy).

## Build it on the platform

Simulate → Environments → Source repository: this repo, entry `app.py`, chat agent. Type `ANTHROPIC_API_KEY` into the environment values yourself.

Tests: `pip install pytest && pytest`.
