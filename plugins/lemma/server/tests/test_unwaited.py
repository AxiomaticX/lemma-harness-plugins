import io
import json
import tomllib
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from mcp import Client

from lemma_mcp import unwaited
from lemma_mcp.client import LemmaClient
from lemma_mcp.client.runs import RunResult
from lemma_mcp.errors import NotFoundError
from lemma_mcp.server import App, build_server, start

PLUGIN = Path(__file__).parents[2]
CALLER = {unwaited.CALLER_META_KEY: "agy-1"}


@pytest.fixture
def app(client: LemmaClient, tmp_path: Path) -> App:
    return App(
        target=client.target,
        client=client,
        project_dir=tmp_path,
        open_browser=False,
        antigravity=True,
        unwaited_dir=tmp_path / "unwaited",
    )


def test_the_stop_hook_names_every_run_without_a_wait(tmp_path: Path):
    unwaited.record(tmp_path, "agy-1", "c1", "r1")
    unwaited.record(tmp_path, "agy-1", "c2", "r2")
    unwaited.record(tmp_path, "agy-2", "c3", "r3")

    decided = unwaited.decide({"conversationId": "agy-1", "continuationActive": False}, tmp_path)

    assert decided["decision"] == "continue"
    assert "conversation_id c1, run_id r1" in decided["reason"]
    assert "conversation_id c2, run_id r2" in decided["reason"]
    assert "r3" not in decided["reason"]


def test_recording_a_newer_run_supersedes_the_previous_one_in_the_same_session(tmp_path: Path):
    unwaited.record(tmp_path, "agy-1", "c1", "r1")
    unwaited.record(tmp_path, "agy-1", "c2", "r2")
    unwaited.record(tmp_path, "agy-1", "c1", "r3")

    assert unwaited.pending(tmp_path, "agy-1") == [
        {"conversation_id": "c2", "run_id": "r2"},
        {"conversation_id": "c1", "run_id": "r3"},
    ]


@pytest.mark.parametrize(
    "event",
    [
        {"conversationId": "agy-1", "continuationActive": True},
        {"conversationId": "agy-other", "continuationActive": False},
        {"conversationId": "../agy-1", "continuationActive": False},
        {},
    ],
)
def test_the_stop_hook_lets_the_turn_end(tmp_path: Path, event: dict):
    unwaited.record(tmp_path, "agy-1", "c1", "r1")

    assert unwaited.decide(event, tmp_path) == {}


async def test_a_started_run_stays_unwaited_until_a_wait_ends_it(
    app: App, api, monkeypatch: pytest.MonkeyPatch
):
    api.get("https://api.test/conversations/c1/plan").mock(return_value=httpx.Response(404))
    api.post("https://api.test/conversations/c1/messages").mock(
        return_value=httpx.Response(202, json={"active": True, "run_id": "r1", "started_at": None})
    )
    outcomes = iter([RunResult("running", None), RunResult("answered", "done")])

    async def fake_wait_window(_client, _conversation_id, _run_id, _window):
        assert unwaited.pending(app.unwaited_dir, "agy-1") == []
        return next(outcomes)

    monkeypatch.setattr("lemma_mcp.server.runs.wait_window", fake_wait_window)
    waiting = {"conversation_id": "c1", "run_id": "r1"}
    message = {"conversation_id": "c1", "content": "go"}

    async with Client(build_server(app)) as client:
        await client.call_tool("send_message", message, meta=CALLER)
        assert unwaited.pending(app.unwaited_dir, "agy-1") == [waiting]

        await client.call_tool("wait_for_result", waiting, meta=CALLER)
        assert unwaited.pending(app.unwaited_dir, "agy-1") == [waiting]

        await client.call_tool("wait_for_result", waiting, meta=CALLER)
        assert unwaited.pending(app.unwaited_dir, "agy-1") == []


async def test_get_result_clears_a_finished_unwaited_run_but_keeps_a_running_one(app: App, api):
    unwaited.record(app.unwaited_dir, "agy-1", "c1", "r1")
    api.get("https://api.test/conversations/c1/runs/r1").mock(
        side_effect=[
            httpx.Response(200, json={"outcome": "running", "answer": None}),
            httpx.Response(200, json={"outcome": "answered", "answer": "done"}),
        ]
    )

    async with Client(build_server(app)) as client:
        await client.call_tool("get_result", {"conversation_id": "c1", "run_id": "r1"}, meta=CALLER)
        assert unwaited.pending(app.unwaited_dir, "agy-1") == [
            {"conversation_id": "c1", "run_id": "r1"}
        ]

        await client.call_tool("get_result", {"conversation_id": "c1", "run_id": "r1"}, meta=CALLER)
        assert unwaited.pending(app.unwaited_dir, "agy-1") == []


async def test_claude_code_records_no_runs(app: App, api):
    api.get("https://api.test/conversations/c1/plan").mock(return_value=httpx.Response(404))
    api.post("https://api.test/conversations/c1/messages").mock(
        return_value=httpx.Response(202, json={"active": True, "run_id": "r1", "started_at": None})
    )
    claude = replace(app, antigravity=False, unwaited_dir=None)
    message = {"conversation_id": "c1", "content": "go"}

    async with Client(build_server(claude)) as client:
        result = await client.call_tool("send_message", message, meta=CALLER)

    assert not result.is_error, result
    assert not app.unwaited_dir.exists()


def test_the_antigravity_stop_hook_runs_the_unwaited_check():
    scripts = tomllib.loads((PLUGIN / "server" / "pyproject.toml").read_text())["project"]
    hooks = json.loads((PLUGIN / "hooks.json").read_text())

    (handler,) = hooks["lemma-unwaited-runs"]["Stop"]
    assert handler["command"].split()[-1] in scripts["scripts"]
    assert scripts["scripts"]["lemma-unwaited"] == "lemma_mcp.unwaited:main"


def test_the_stop_hook_finds_runs_in_whichever_environment_recorded_them(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    # The server started in demo; production has since been saved, but the hook still sees it.
    monkeypatch.setenv("PLUGIN_DATA", str(tmp_path))
    unwaited.record(tmp_path / "environments" / "demo" / "unwaited", "agy-1", "c1", "r1")
    unwaited.record(tmp_path / "unwaited", "agy-1", "c2", "r2")

    decided = unwaited.decide(
        {"conversationId": "agy-1", "continuationActive": False}, *unwaited.every_directory()
    )

    assert "conversation_id c1, run_id r1" in decided["reason"]
    assert "conversation_id c2, run_id r2" in decided["reason"]


async def test_waiting_forgets_a_run_recorded_in_another_environment(
    app: App, api, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    other = tmp_path / "environments" / "demo" / "unwaited"
    unwaited.record(other, "agy-1", "c9", "r9")

    async def unknown_here(*_args):
        raise NotFoundError("run r9 is not in this environment")

    monkeypatch.setattr("lemma_mcp.server.runs.wait_window", unknown_here)
    here = replace(app, unwaited_base=tmp_path)

    async with Client(build_server(here)) as client:
        result = await client.call_tool(
            "wait_for_result", {"conversation_id": "c9", "run_id": "r9"}, meta=CALLER
        )

    assert result.is_error
    assert unwaited.pending(other, "agy-1") == []


def _run_hook(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> dict:
    event = {"conversationId": "agy-1", "continuationActive": False}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    unwaited.main()
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    ("saved", "asks"), [("demo", True), ("https://lemma.unreachable.example", False)]
)
async def test_the_stop_hook_asks_for_a_wait_only_when_the_running_server_has_its_tools(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    tmp_path: Path,
    api,
    saved: str,
    asks: bool,
):
    for name in ("LEMMA_ENV", "CLAUDE_PLUGIN_OPTION_ENVIRONMENT", "PLUGIN_DATA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LEMMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LEMMA_HARNESS", "antigravity")
    api.get(f"{saved}/.well-known/lemma-plugin.json").mock(return_value=httpx.Response(404))
    (tmp_path / "antigravity.json").write_text(json.dumps({"environment": saved}))
    unwaited.record(tmp_path / "unwaited", "agy-1", "c1", "r1")
    tools = {tool.name for tool in await start().list_tools()}
    assert ("wait_for_result" in tools) is asks

    # What is saved after the server started does not change what it serves.
    (tmp_path / "antigravity.json").write_text(json.dumps({"environment": "demo"}))
    answer = _run_hook(monkeypatch, capsys)

    assert answer.get("decision") == ("continue" if asks else None)


def test_the_stop_hook_asks_for_waits_when_no_server_left_a_record(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, tmp_path: Path
):
    monkeypatch.setenv("PLUGIN_DATA", str(tmp_path))
    unwaited.record(tmp_path / "unwaited", "agy-1", "c1", "r1")

    assert _run_hook(monkeypatch, capsys)["decision"] == "continue"
