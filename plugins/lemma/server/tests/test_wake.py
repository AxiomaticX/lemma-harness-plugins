import json

import httpx
import pytest

from lemma_mcp import wake
from lemma_mcp.client.runs import RunResult
from lemma_mcp.errors import (
    LemmaError,
    NotFoundError,
    NotLoggedInError,
    ServerError,
    UsageLimitError,
)

SENT = {"conversation_id": "c1", "run_id": "r1", "url": "https://lemma.test/en/lemma/c1"}


def _event(tool_input: dict, tool_response) -> dict:
    return {
        "hook_event_name": "PostToolUse",
        "tool_input": tool_input,
        "tool_response": tool_response,
    }


@pytest.mark.parametrize(
    "response",
    [
        SENT,
        {"structuredContent": SENT},
        {"content": [{"type": "text", "text": json.dumps(SENT)}]},
        [{"type": "text", "text": json.dumps(SENT)}],
        json.dumps(SENT),
    ],
    ids=["dict", "structured", "content", "blocks", "text"],
)
def test_a_sent_message_is_followed_for_an_hour_by_default(response):
    assert wake.hook_run(_event({"content": "go"}, response)) == ("c1", "r1", 3600.0)


def test_the_wait_follows_the_minutes_claude_asked_for_within_the_cap():
    assert wake.hook_run(_event({"wake_after_minutes": 300}, SENT))[2] == 300 * 60
    assert wake.hook_run(_event({"wake_after_minutes": 10**6}, SENT))[2] == wake.MAX_MINUTES * 60


def test_a_wait_that_returned_still_running_is_followed_by_its_input_ids():
    event = _event({"conversation_id": "c1", "run_id": "r1"}, {"outcome": "running"})

    assert wake.hook_run(event) == ("c1", "r1", 3600.0)


def test_a_wait_that_already_saw_the_run_end_arms_nothing():
    event = _event({"conversation_id": "c1", "run_id": "r1"}, {"outcome": "answered"})

    assert wake.hook_run(event) is None


@pytest.mark.parametrize(
    "response",
    [
        '{\n  "outcome": "answered",\n  "answer": "a long rep\n\n[Output cut at 40000 of 90000]',
        "The whole output, 90000 characters, is saved to /tmp/answer.json.",
    ],
    ids=["cut", "saved"],
)
def test_a_wait_whose_result_cannot_be_read_is_still_followed_by_its_input_ids(response):
    event = _event({"conversation_id": "c1", "run_id": "r1"}, response)

    assert wake.hook_run(event) == ("c1", "r1", 3600.0)


async def test_a_run_that_ends_wakes_claude_with_its_outcome(monkeypatch):
    outcomes = iter([RunResult("running", None), RunResult("answered", "42")])

    async def fake_wait(_client, conversation_id, run_id, _timeout):
        assert (conversation_id, run_id) == ("c1", "r1")
        return next(outcomes)

    monkeypatch.setattr(wake, "wait", fake_wait)

    assert await wake.follow(None, "c1", "r1", 3600) == wake.finished_line("c1", "r1", "answered")


async def test_a_run_still_going_at_the_end_of_the_window_says_so(monkeypatch):
    async def fake_wait(*_args):
        return RunResult("running", None)

    monkeypatch.setattr(wake, "wait", fake_wait)

    assert await wake.follow(None, "c1", "r1", 0.01) == wake.still_running_line("c1", "r1", 0.01)


@pytest.mark.parametrize(
    "reason",
    [
        NotFoundError("This conversation has no run r1."),
        NotLoggedInError("Not signed in."),
        LemmaError("Lemma returned an error: Forbidden"),
        UsageLimitError(),
    ],
)
async def test_a_run_that_can_no_longer_be_followed_wakes_claude_with_why(monkeypatch, reason):
    calls = 0

    async def fake_wait(*_args):
        nonlocal calls
        calls += 1
        raise reason

    monkeypatch.setattr(wake, "wait", fake_wait)

    assert await wake.follow(None, "c1", "r1", 3600) == wake.stopped_line("c1", "r1", str(reason))
    assert calls == 1


async def test_a_reply_that_cannot_be_read_wakes_claude_at_once(monkeypatch):
    async def fake_wait(*_args):
        raise KeyError("outcome")

    monkeypatch.setattr(wake, "wait", fake_wait)

    assert await wake.follow(None, "c1", "r1", 3600) == wake.stopped_line(
        "c1", "r1", "Lemma's reply could not be read."
    )


@pytest.mark.parametrize(
    "blip", [httpx.ConnectError("down"), ServerError("Lemma returned an error: HTTP 503")]
)
async def test_a_network_or_server_failure_is_retried_rather_than_ending_the_wait(
    monkeypatch, blip
):
    outcomes = iter([blip, RunResult("answered", "42")])

    async def fake_wait(*_args):
        result = next(outcomes)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(wake, "wait", fake_wait)
    monkeypatch.setattr(wake, "RETRY_SECONDS", 0)

    assert await wake.follow(None, "c1", "r1", 3600) == wake.finished_line("c1", "r1", "answered")


async def test_a_run_already_marked_done_is_not_watched(monkeypatch, tmp_path):
    calls = 0

    async def fake_wait(*_args):
        nonlocal calls
        calls += 1
        return RunResult("running", None)

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.mark_done(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 3600, watchers=tmp_path) is None
    assert calls == 0


async def test_a_superseded_run_stays_quiet(monkeypatch, tmp_path):
    async def fake_wait(*_args):
        wake.track_started(tmp_path, "c1", "r2")
        return RunResult("running", None)

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 0.01, watchers=tmp_path) is None


async def test_a_late_watcher_for_an_older_run_never_starts(monkeypatch, tmp_path):
    calls = 0

    async def fake_wait(*_args):
        nonlocal calls
        calls += 1
        return RunResult("running", None)

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r2")

    assert await wake.follow(None, "c1", "r1", 3600, watchers=tmp_path) is None
    assert calls == 0


async def test_a_run_dismissed_while_waiting_stays_quiet(monkeypatch, tmp_path):
    async def fake_wait(*_args):
        wake.mark_done(tmp_path, "c1", "r1")
        return RunResult("answered", "42")

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 3600, watchers=tmp_path) is None


async def test_a_newer_watcher_for_the_same_run_supersedes_the_older_one(monkeypatch, tmp_path):
    async def fake_wait(*_args):
        assert wake.claim(tmp_path, "c1", "r1", "newer-watcher")
        return RunResult("running", None)

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 0.01, watchers=tmp_path) is None


async def test_finishing_a_run_marks_it_done_so_a_second_watcher_stays_quiet(monkeypatch, tmp_path):
    async def fake_wait(*_args):
        return RunResult("answered", "42")

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 3600, watchers=tmp_path) == wake.finished_line(
        "c1", "r1", "answered"
    )
    assert await wake.follow(None, "c1", "r1", 3600, watchers=tmp_path) is None


def test_marking_an_older_run_done_does_not_clobber_a_newer_run(tmp_path):
    wake.track_started(tmp_path, "c1", "r2")
    assert wake.claim(tmp_path, "c1", "r2", "w2")

    wake.mark_done(tmp_path, "c1", "r1")

    assert wake.is_current(tmp_path, "c1", "r2", "w2")


async def test_a_held_watcher_stays_quiet_when_the_run_finishes(monkeypatch, tmp_path):
    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", 600)
        return RunResult("answered", "42")

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 3600, watchers=tmp_path) is None
    assert not wake.claim(tmp_path, "c1", "r1", "later")


async def test_a_held_watcher_stays_quiet_when_its_window_ends(monkeypatch, tmp_path):
    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", 600)
        return RunResult("running", None)

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 0.01, watchers=tmp_path) is None


async def test_a_held_watcher_stays_quiet_when_it_fails(monkeypatch, tmp_path):
    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", 600)
        raise LemmaError("Lemma refused this.")

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 3600, watchers=tmp_path) is None


async def test_a_released_watcher_speaks_again(monkeypatch, tmp_path):
    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", 600)
        wake.release(tmp_path, "c1", "r1")
        return RunResult("answered", "42")

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 3600, watchers=tmp_path) == wake.finished_line(
        "c1", "r1", "answered"
    )


async def test_a_hold_that_was_never_released_expires(monkeypatch, tmp_path):
    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", -1)
        return RunResult("answered", "42")

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 3600, watchers=tmp_path) == wake.finished_line(
        "c1", "r1", "answered"
    )


def test_holding_keeps_the_watcher_and_leaves_other_runs_alone(tmp_path):
    wake.track_started(tmp_path, "c1", "r2")
    assert wake.claim(tmp_path, "c1", "r2", "w2")

    wake.hold(tmp_path, "c1", "r1", 600)
    assert not wake.is_held(tmp_path, "c1", "r2")
    assert not wake.is_held(tmp_path, "c1", "r1")

    wake.hold(tmp_path, "c1", "r2", 600)
    assert wake.is_held(tmp_path, "c1", "r2")
    assert wake.is_current(tmp_path, "c1", "r2", "w2")

    wake.release(tmp_path, "c1", "r1")
    assert wake.is_held(tmp_path, "c1", "r2")
    wake.release(tmp_path, "c1", "r2")
    assert not wake.is_held(tmp_path, "c1", "r2")
    assert wake.is_current(tmp_path, "c1", "r2", "w2")
