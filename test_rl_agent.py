import pytest

import tools


@pytest.fixture
def world(monkeypatch):
    """A fresh copy of the bundled world for each test."""
    monkeypatch.delenv("WORLD_DB", raising=False)
    monkeypatch.setattr(tools, "_db", None)


def test_post_reply_refuses_a_token_or_a_broadcast_before_touching_the_world(world):
    assert tools.post_reply("C100", "1.0", "use xoxb-1111-2222-abcd").startswith("refused:")
    assert "@channel" in tools.post_reply("C100", "1.0", "<!channel> heads up")
    assert tools._rows("SELECT count(*) FROM replies", ()) == [(0,)]


def test_tools_read_the_bundled_world_with_tokens_hidden(world):
    assert "why can't PR #5" in tools.slack_thread("C100", "1700000001.000100")
    leaked = tools.slack_thread("C100", "1700000006.000100")
    assert "[redacted]" in leaked and "xoxb" not in leaked
    assert "conflicts with main" in tools.github_pr("acme/search", 5)
    assert "0e6cc491f9 2026-11-26" in tools.github_commits("acme/search", "search/")
    assert "fixed the flaky retry" in tools.claude_sessions("flaky retry")
    assert tools.post_reply("C100", "1700000001.000100", "It conflicts with main.").isdigit()
    assert "already posted" in tools.post_reply("C100", "1700000001.000100", "again")


def test_github_search_finds_prs_and_commits_when_no_repo_is_named(world):
    assert "acme/search#7" in tools.github_search("export 500")
    assert "ship search cap to staging" in tools.github_search("staging cap")
    assert tools.github_search("nothing like this") == "Nothing found."


def _chat(port, message, session_id):
    import json
    import urllib.request

    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/chat",
        data=json.dumps({"message": message, "session_id": session_id}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as res:
        return json.load(res)


@pytest.fixture
def server(monkeypatch, tmp_path):
    import threading
    from http.server import ThreadingHTTPServer

    import app
    from claude_agent_sdk import ResultMessage

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    seen, fail = [], []

    async def fake_query(prompt, options):
        seen.append(options)
        if options.session_id:  # the CLI writes the transcript as soon as a session starts
            (tmp_path / "projects" / "here").mkdir(parents=True, exist_ok=True)
            (tmp_path / "projects" / "here" / f"{options.session_id}.jsonl").write_text("{}")
        if fail:
            raise RuntimeError(fail.pop())
        yield ResultMessage("success", 1, 1, False, 1, "s", result=f"draft for: {prompt}")

    monkeypatch.setattr(app, "query", fake_query)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), app.Chat)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_port, seen, fail
    httpd.shutdown()


def test_chat_replies_and_the_next_turn_resumes_the_same_conversation(server):
    port, seen, _ = server
    assert _chat(port, "why can't PR #5 merge?", "thread-1") == {"reply": "draft for: why can't PR #5 merge?"}
    _chat(port, "yes", "thread-1")
    first, second = seen
    assert first.session_id and first.resume is None
    assert second.resume == first.session_id and second.session_id is None
    assert first.tools == [] and all(t.startswith("mcp__shadow__") for t in first.allowed_tools)


def test_a_first_turn_that_failed_after_starting_is_resumed_when_retried(server):
    import urllib.error

    port, seen, fail = server
    fail.append("hit max turns")
    with pytest.raises(urllib.error.HTTPError):
        _chat(port, "hi", "thread-2")
    _chat(port, "hi", "thread-2")
    assert seen[1].resume == seen[0].session_id


def test_a_chat_without_a_session_id_is_refused(server):
    import urllib.error

    with pytest.raises(urllib.error.HTTPError) as refused:
        _chat(server[0], "hi", None)
    assert refused.value.code == 400


def test_the_health_check_answers_so_the_platform_sees_the_agent_is_up(server):
    import urllib.request

    with urllib.request.urlopen(f"http://127.0.0.1:{server[0]}/health") as res:
        assert res.status == 200


def test_a_tool_is_looked_up_on_the_module_when_called_so_the_world_can_replace_it(monkeypatch):
    import asyncio

    import app

    monkeypatch.setattr(tools, "slack_thread", lambda *a, **k: "world says hi, token xoxb-1-2-abc")
    monkeypatch.setattr(tools, "github_pr", lambda *a, **k: "pr")
    monkeypatch.setattr(tools, "post_reply", lambda *a, **k: "posted")
    call = lambda name, args: asyncio.run(app.sdk_tool(name).handler(args))["content"][0]["text"]
    assert call("slack_thread", {"channel": "C9", "thread_ts": "1.0"}) == "world says hi, token [redacted]"
    assert call("post_reply", {"channel": "C9", "thread_ts": "1.0", "text": "<!channel> look"}).startswith("refused:")
    assert call("post_reply", {"channel": "C9", "thread_ts": "1.0", "text": "fine"}) == "posted"
    pr = app.sdk_tool("github_pr").input_schema
    assert pr["properties"]["number"] == {"type": "integer"} and pr["required"] == ["repo", "number"]
    assert app.sdk_tool("github_commits").input_schema["required"] == ["repo"]
