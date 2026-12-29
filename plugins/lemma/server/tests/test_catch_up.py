"""What the start-up hook tells the user about runs that ended with nobody following them."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from lemma_mcp import catch_up, wake
from lemma_mcp.config import state_dir

PROJECT = "/work/project"
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "catch-up"
RUN_URL = "https://api.test/conversations/{}/runs/{}"


@pytest.fixture
def root(session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(wake, "_watching", {})
    return wake.watchers_dir(tmp_path)


def ended(api, conversation_id: str, run_id: str, outcome: str = "answered"):
    return api.get(RUN_URL.format(conversation_id, run_id)).mock(
        return_value=httpx.Response(200, json={"outcome": outcome, "answer": "secret 42"})
    )


async def said(client, root: Path, project: str = PROJECT) -> dict | None:
    """What the hook prints at a start in ``project``, or None when it says nothing."""
    printed: list[str] = []
    await catch_up.catch_up(client, root, project, say=printed.append)
    assert len(printed) <= 1
    return json.loads(printed[0]) if printed else None


async def test_a_run_that_ended_while_closed_is_told_to_the_user_and_claude_once(client, api, root):
    ended(api, "c1", "r1")
    wake.track_started(root, "c1", "r1", PROJECT)

    first = await said(client, root)

    assert "with an answer: https://lemma.test/en/lemma/c1" in first["systemMessage"]
    context = first["hookSpecificOutput"]
    assert context["hookEventName"] == "SessionStart"
    assert wake.finished_line("c1", "r1", "answered") in context["additionalContext"]
    assert "secret 42" not in json.dumps(first)
    assert await said(client, root) is None


async def test_every_ended_run_is_told_and_one_still_going_is_told_at_a_later_start(
    client, api, root
):
    ended(api, "c1", "r1", "waiting_for_input")
    ended(api, "c2", "r2", "no_answer")
    ended(api, "c3", "r3", "running")
    for n in (1, 2, 3):
        wake.track_started(root, f"c{n}", f"r{n}", PROJECT)

    first = await said(client, root)

    assert "needs your input: https://lemma.test/en/lemma/c1" in first["systemMessage"]
    assert "without an answer: https://lemma.test/en/lemma/c2" in first["systemMessage"]
    assert "c3" not in json.dumps(first)

    ended(api, "c3", "r3")
    assert "lemma/c3" in (await said(client, root))["systemMessage"]


async def test_one_run_that_cannot_be_read_does_not_hide_the_others(client, api, root):
    ended(api, "c1", "r1")
    api.get(RUN_URL.format("c2", "r2")).mock(return_value=httpx.Response(200, json={}))
    for n in (1, 2):
        wake.track_started(root, f"c{n}", f"r{n}", PROJECT)

    assert "lemma/c1" in (await said(client, root))["systemMessage"]


async def test_a_run_is_not_marked_told_when_the_line_could_not_be_printed(client, api, root):
    ended(api, "c1", "r1")
    wake.track_started(root, "c1", "r1", PROJECT)

    def closed(_line: str) -> None:
        raise BrokenPipeError

    with pytest.raises(BrokenPipeError):
        await catch_up.catch_up(client, root, PROJECT, say=closed)

    assert await said(client, root) is not None


@pytest.mark.parametrize("heard", [True, False], ids=["claude-open", "claude-killed"])
async def test_a_woken_claude_was_told_only_if_it_was_there_to_hear(
    client, api, root, monkeypatch, heard
):
    async def fake_wait(*_args):
        return wake.RunResult("answered", "42")

    def say(_line: str) -> None:
        if not heard:
            raise BrokenPipeError

    monkeypatch.setattr(wake, "wait", fake_wait)
    ended(api, "c1", "r1")
    wake.track_started(root, "c1", "r1", PROJECT)
    line = await wake.follow(None, "c1", "r1", 60, watchers=root)

    assert wake.tell(root, "c1", "r1", line, say=say) is heard
    wake._watching.clear()  # the waiter exits

    assert (await said(client, root) is None) is heard


async def test_a_waiter_killed_with_its_window_leaves_the_run_to_the_next_start(client, api, root):
    ended(api, "c1", "r1")
    wake.track_started(root, "c1", "r1", PROJECT)
    code = (
        "import sys, time; from pathlib import Path; from lemma_mcp import wake;"
        "assert wake.claim(Path(sys.argv[1]), 'c1', 'r1', 'w1');"
        "print('following', flush=True); time.sleep(60)"
    )
    with subprocess.Popen(
        [sys.executable, "-c", code, str(root)], stdout=subprocess.PIPE, text=True
    ) as waiter:
        assert waiter.stdout.readline() == "following\n"
        assert await said(client, root) is None
        waiter.terminate()

    assert await said(client, root) is not None


async def test_a_second_window_opened_meanwhile_is_silent(client, api, root):
    """Both windows read the run before either has told it; only the first gets to."""
    wake.track_started(root, "c1", "r1", PROJECT)
    found = [catch_up.Ended("c1", "r1", "answered", time.time())]
    printed: list[str] = []

    for _window in range(2):
        catch_up.announce(client.target, root, PROJECT, found, say=printed.append)

    assert len(printed) == 1


async def test_silent_about_a_run_claude_already_read(client, api, root):
    route = ended(api, "c1", "r1")
    wake.track_started(root, "c1", "r1", PROJECT)
    wake.mark_done(root, "c1", "r1")

    assert await said(client, root) is None
    assert not route.called


@pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
async def test_silent_about_a_run_another_window_is_following(
    client, api, root, monkeypatch, windows
):
    unlink = Path.unlink

    def refuse(path: Path, **kwargs) -> None:
        if path.suffix == ".watching" and path.exists():
            raise PermissionError(f"{path} is open")
        unlink(path, **kwargs)  # such as the file filelock probes the folder with

    if windows:  # it doesn't remove a file another process has open
        monkeypatch.setattr(Path, "unlink", refuse)
    route = ended(api, "c1", "r1")
    wake.track_started(root, "c1", "r1", PROJECT)
    assert wake.claim(root, "c1", "r1", "older")
    _, older = wake._watching.popitem()
    assert wake.claim(root, "c1", "r1", "newer")
    older.release()  # the superseded waiter exits later

    assert await said(client, root) is None
    assert not route.called


async def test_silent_about_a_run_another_window_is_waiting_on_in_the_foreground(client, api, root):
    ended(api, "c1", "r1")
    wake.track_started(root, "c1", "r1", PROJECT)
    wake.hold(root, "c1", "r1", 60)

    assert await said(client, root) is None


async def test_silent_about_other_projects(client, api, root):
    route = ended(api, "c1", "r1")
    wake.track_started(root, "c1", "r1", PROJECT)

    assert await said(client, root, "/work/other") is None
    assert not route.called
    assert await said(client, root) is not None


@pytest.mark.parametrize("done", [True, False])
async def test_silent_about_records_from_older_versions_and_broken_ones(client, root, done):
    root.mkdir(parents=True)
    (root / "c1.json").write_text(json.dumps({"run_id": "r1", "done": done, "watcher": None}))
    (root / "c2.json").write_text("not json")
    (root / "c3.json").write_text(json.dumps({"told": False, "project": PROJECT}))

    assert await said(client, root) is None
    assert wake.claim(root, "c1", "r1", "w1") is not done


async def test_silent_when_offline_and_told_at_the_next_start(client, api, root):
    api.get(RUN_URL.format("c1", "r1")).mock(side_effect=httpx.ConnectError("offline"))
    wake.track_started(root, "c1", "r1", PROJECT)

    assert await said(client, root) is None

    ended(api, "c1", "r1")
    assert await said(client, root) is not None


async def test_silent_when_lemma_does_not_answer_in_time(client, api, root, monkeypatch):
    async def never(*_args):
        await catch_up.asyncio.sleep(60)

    monkeypatch.setattr(catch_up, "result", never)
    monkeypatch.setattr(catch_up, "CHECK_SECONDS", 0.05)
    wake.track_started(root, "c1", "r1", PROJECT)

    started = time.monotonic()
    assert await said(client, root) is None
    assert time.monotonic() - started < 5


def test_silent_when_signed_out_without_opening_a_browser(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("LEMMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", PROJECT)
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_ENVIRONMENT", raising=False)
    monkeypatch.delenv("LEMMA_ENV", raising=False)
    monkeypatch.setattr("webbrowser.open", lambda *_: pytest.fail("opened a browser"))
    root = wake.watchers_dir(state_dir(catch_up.resolve_target()))
    wake.track_started(root, "c1", "r1", PROJECT)

    catch_up.main()

    assert capsys.readouterr().out == ""
    assert catch_up.untold(root, PROJECT)


async def test_a_run_lemma_no_longer_has_is_forgotten(client, api, root):
    route = api.get(RUN_URL.format("c1", "r1")).mock(return_value=httpx.Response(404))
    wake.track_started(root, "c1", "r1", PROJECT)

    assert await said(client, root) is None
    assert await said(client, root) is None
    assert route.call_count == 1
    assert list(root.iterdir()) == []


async def test_a_newer_run_is_kept_when_lemma_no_longer_has_the_one_before(client, api, root):
    def superseded(_request) -> httpx.Response:
        wake.track_started(root, "c1", "r2", PROJECT)
        return httpx.Response(404)

    api.get(RUN_URL.format("c1", "r1")).mock(side_effect=superseded)
    wake.track_started(root, "c1", "r1", PROJECT)

    assert await said(client, root) is None
    assert [run.run_id for run in catch_up.untold(root, PROJECT)] == ["r2"]


def test_waiting_again_keeps_where_and_when_the_run_started(root):
    wake.track_started(root, "c1", "r1", PROJECT)
    (before,) = catch_up.untold(root, PROJECT)

    wake.track_started(root, "c1", "r1", "/work/other")

    assert catch_up.untold(root, PROJECT) == [before]


def test_records_untouched_for_a_month_are_removed_when_a_run_starts(root):
    for name in ("old", "recent"):
        wake.track_started(root, name, "r1", PROJECT)
    month_ago = time.time() - wake.KEEP_SECONDS - 60
    os.utime(root / "old.json", (month_ago, month_ago))

    wake.track_started(root, "new", "r1", PROJECT)

    assert {p.stem for p in root.iterdir()} == {"recent", "new"}


def test_a_start_clears_old_records_of_every_project_and_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("LEMMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", PROJECT)
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_ENVIRONMENT", raising=False)
    monkeypatch.delenv("LEMMA_ENV", raising=False)
    month_ago = time.time() - wake.KEEP_SECONDS - 60
    for home in (tmp_path, tmp_path / "environments" / "lemma.example.com"):
        old = wake.watchers_dir(home)
        wake.track_started(old, "c1", "r1", "/work/other")
        os.utime(old / "c1.json", (month_ago, month_ago))

    catch_up.main()

    assert not list(tmp_path.rglob("c1.*"))


def _start(tmp_path: Path, **env: str) -> str:
    """Run the hook's script with a stand-in for uv that says it was called."""
    uv = tmp_path / "bin" / "uv"
    uv.parent.mkdir(exist_ok=True)
    uv.write_text('#!/bin/sh\necho "started $*"\n')
    uv.chmod(0o755)
    done = subprocess.run(
        [str(SCRIPT)],
        env={"PATH": f"{uv.parent}:/usr/bin:/bin", "HOME": str(tmp_path)} | env,
        capture_output=True,
        text=True,
    )
    assert (done.returncode, done.stderr) == (0, "")
    return done.stdout


@pytest.mark.parametrize("home", ["", "environments/lemma.example.com"])
def test_the_script_starts_python_only_when_a_run_is_untold(tmp_path, home):
    root = wake.watchers_dir(tmp_path / ".lemma-mcp" / home)
    assert _start(tmp_path) == ""

    wake.track_started(root, "c1", "r1", PROJECT)
    assert _start(tmp_path).endswith("lemma-catch-up\n")

    wake.mark_done(root, "c1", "r1")
    assert _start(tmp_path) == ""


@pytest.mark.parametrize("entrypoint", ["sdk-cli", "sdk-ts", "sdk-py"])
def test_the_script_is_silent_in_a_run_nobody_watches(tmp_path, entrypoint):
    wake.track_started(wake.watchers_dir(tmp_path / ".lemma-mcp"), "c1", "r1", PROJECT)

    assert _start(tmp_path, CLAUDE_CODE_ENTRYPOINT=entrypoint) == ""
    assert _start(tmp_path, CLAUDE_CODE_ENTRYPOINT="claude-vscode") != ""
