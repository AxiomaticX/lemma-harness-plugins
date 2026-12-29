import asyncio
import io
import json
import sys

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


async def test_a_run_that_failed_wakes_claude_with_lemmas_reason_quoted(monkeypatch):
    async def fake_wait(*_args):
        return RunResult("no_answer", None, reason='The model is "overloaded".')

    monkeypatch.setattr(wake, "wait", fake_wait)

    assert await wake.follow(None, "c1", "r1", 3600) == (
        "Lemma run r1 in session c1 finished: no_answer. Read it with get_result. "
        'Lemma\'s reason: "The model is \\"overloaded\\"."'
    )


def test_a_reason_in_any_script_prints_on_any_stdout():
    reason = "λ ≤ 5 模型…"

    line = wake.finished_line("c1", "r1", "no_answer", reason)

    assert line.isascii()
    assert json.loads(line.split("Lemma's reason: ")[1]) == reason


async def test_a_run_that_ended_without_a_reason_wakes_claude_as_before(monkeypatch):
    async def fake_wait(*_args):
        return RunResult("no_answer", None)

    monkeypatch.setattr(wake, "wait", fake_wait)

    assert await wake.follow(None, "c1", "r1", 3600) == (
        "Lemma run r1 in session c1 finished: no_answer. Read it with get_result."
    )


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


def _later(fn, *args) -> None:
    """What a foreground wait_for_result does a moment after the watcher has its own result."""
    asyncio.get_running_loop().call_later(0.05, fn, *args)


@pytest.fixture
def fast_hold(monkeypatch):
    monkeypatch.setattr(wake, "HOLD_POLL_SECONDS", 0.01)


async def test_a_held_watcher_stays_quiet_when_the_wait_reports_the_finished_run(
    monkeypatch, tmp_path, fast_hold
):
    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", 600)
        _later(wake.mark_done, tmp_path, "c1", "r1")
        return RunResult("answered", "42")

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 3600, watchers=tmp_path) is None
    assert not wake.claim(tmp_path, "c1", "r1", "later")


async def test_a_held_watcher_announces_a_finished_run_the_wait_failed_to_report(
    monkeypatch, tmp_path, fast_hold
):
    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", 600)
        _later(wake.release, tmp_path, "c1", "r1")
        return RunResult("answered", "42")

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 3600, watchers=tmp_path) == wake.finished_line(
        "c1", "r1", "answered"
    )
    assert not wake.claim(tmp_path, "c1", "r1", "later")


async def test_a_held_watcher_does_not_mark_the_run_done_before_the_wait_lets_go(
    monkeypatch, tmp_path, fast_hold
):
    seen: list[bool] = []

    def check_then_release():
        seen.append(wake.claim(tmp_path, "c1", "r1", "probe"))
        wake.release(tmp_path, "c1", "r1")

    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", 600)
        _later(check_then_release)
        return RunResult("answered", "42")

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    await wake.follow(None, "c1", "r1", 3600, watchers=tmp_path)
    assert seen == [True]


async def test_a_held_watcher_stays_quiet_when_the_wait_hands_over_a_running_run(
    monkeypatch, tmp_path, fast_hold
):
    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", 600)
        _later(wake.track_started, tmp_path, "c1", "r1")
        return RunResult("running", None)

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 0.01, watchers=tmp_path) is None


async def test_a_held_watcher_whose_window_ended_speaks_once_a_failed_wait_lets_go(
    monkeypatch, tmp_path, fast_hold
):
    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", 600)
        _later(wake.release, tmp_path, "c1", "r1")
        return RunResult("running", None)

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 0.01, watchers=tmp_path) == wake.still_running_line(
        "c1", "r1", 0.01
    )


async def test_a_held_watcher_reads_the_run_again_before_it_calls_it_still_running(
    monkeypatch, tmp_path, fast_hold
):
    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", 600)
        _later(wake.release, tmp_path, "c1", "r1")
        return RunResult("running", None)

    async def finished_meanwhile(*_args):
        return RunResult("answered", "42")

    monkeypatch.setattr(wake, "wait", fake_wait)
    monkeypatch.setattr(wake, "result", finished_meanwhile)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 0.01, watchers=tmp_path) == wake.finished_line(
        "c1", "r1", "answered"
    )
    assert await wake.follow(None, "c1", "r1", 0.01, watchers=tmp_path) is None


async def test_a_held_watcher_that_reads_the_run_again_keeps_the_reason(
    monkeypatch, tmp_path, fast_hold
):
    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", 600)
        _later(wake.release, tmp_path, "c1", "r1")
        return RunResult("running", None, reason="overloaded")

    async def failed_meanwhile(*_args):
        return RunResult("no_answer", None)

    monkeypatch.setattr(wake, "wait", fake_wait)
    monkeypatch.setattr(wake, "result", failed_meanwhile)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 0.01, watchers=tmp_path) == wake.finished_line(
        "c1", "r1", "no_answer", "overloaded"
    )


async def test_a_held_watcher_that_failed_announces_a_run_that_finished_meanwhile(
    monkeypatch, tmp_path, fast_hold
):
    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", 600)
        _later(wake.release, tmp_path, "c1", "r1")
        raise LemmaError("Lemma refused this.")

    async def finished_meanwhile(*_args):
        return RunResult("answered", "42")

    monkeypatch.setattr(wake, "wait", fake_wait)
    monkeypatch.setattr(wake, "result", finished_meanwhile)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 3600, watchers=tmp_path) == wake.finished_line(
        "c1", "r1", "answered"
    )


async def test_a_watcher_that_was_never_held_does_not_read_the_run_again(monkeypatch, tmp_path):
    async def fake_wait(*_args):
        return RunResult("running", None)

    async def unexpected(*_args):
        raise AssertionError("read the run again")

    monkeypatch.setattr(wake, "wait", fake_wait)
    monkeypatch.setattr(wake, "result", unexpected)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 0.01, watchers=tmp_path) == wake.still_running_line(
        "c1", "r1", 0.01
    )


async def test_a_held_watcher_that_fails_waits_for_the_wait_before_it_speaks(
    monkeypatch, tmp_path, fast_hold
):
    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", 600)
        _later(wake.mark_done, tmp_path, "c1", "r1")
        raise LemmaError("Lemma refused this.")

    monkeypatch.setattr(wake, "wait", fake_wait)
    wake.track_started(tmp_path, "c1", "r1")

    assert await wake.follow(None, "c1", "r1", 3600, watchers=tmp_path) is None


async def test_a_hold_that_was_never_released_expires(monkeypatch, tmp_path, fast_hold):
    async def fake_wait(*_args):
        wake.hold(tmp_path, "c1", "r1", 0.05)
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


def test_a_stopped_wait_wakes_claude_on_a_stdout_that_is_not_utf8(monkeypatch):
    why = "Lemma returned an error: λ ≤ 5 模型"
    event = _event({}, {"conversation_id": "c1", "run_id": "r1"})
    out = io.BytesIO()

    async def stopped(*_args, **_kwargs):
        return wake.stopped_line("c1", "r1", why)

    monkeypatch.setattr(wake, "follow", stopped)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(out, encoding="cp1252"))

    with pytest.raises(SystemExit) as exited:
        wake.main()

    assert exited.value.code == wake.WAKE_CLAUDE
    assert out.getvalue().decode("utf-8").strip() == wake.stopped_line("c1", "r1", why)
