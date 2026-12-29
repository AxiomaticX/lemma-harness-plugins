"""Starting a run on a session, reading how it ended, and waiting for it."""

import asyncio
import contextlib
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

import httpx

from ..errors import LemmaError, ServerError
from . import LemmaClient

RUNNING = "running"
NO_ANSWER = "no_answer"
STREAM_TYPES = "RUN_STARTED,RUN_FINISHED,RUN_ERROR"
MAX_REASON_CHARS = 500
SEND_READ_TIMEOUT_SECONDS = 75.0
STREAM_READ_TIMEOUT_SECONDS = 90.0
MIN_STREAM_SECONDS = 5.0
POLL_SECONDS = 5.0
CHUNK_SECONDS = 600.0
RETRY_SECONDS = 60.0


@dataclass(frozen=True)
class RunResult:
    outcome: str
    answer: str | None
    questions: tuple[dict[str, str], ...] = ()
    reason: str | None = None

    def with_reason(self, reason: str | None) -> "RunResult":
        """This result with an earlier-read ``reason``, unless it has one or the run ended well.
        A running result keeps it too: the stored result can lag behind the stream."""
        if self.reason or self.outcome not in (RUNNING, NO_ANSWER):
            return self
        return replace(self, reason=reason)


async def send(
    client: LemmaClient,
    conversation_id: str,
    content: str | None,
    file_ids: list[str],
    options: dict[str, Any],
) -> str:
    """Start the session's next run with one message; returns the run id."""
    message = {"content": content} if content is not None else {}
    response = await client.request(
        "POST",
        f"/conversations/{conversation_id}/messages",
        json={**message, "file_ids": file_ids, **options},
        timeout=httpx.Timeout(30.0, read=SEND_READ_TIMEOUT_SECONDS),
    )
    return response.json()["run_id"]


async def result(client: LemmaClient, conversation_id: str, run_id: str) -> RunResult:
    response = await client.request("GET", f"/conversations/{conversation_id}/runs/{run_id}")
    body = response.json()
    return RunResult(
        outcome=body["outcome"],
        answer=body.get("answer"),
        questions=tuple(
            {"id": q["id"], "message": q.get("message", "")} for q in body.get("questions") or []
        ),
    )


async def answer(
    client: LemmaClient, conversation_id: str, run_id: str, answers: list[dict[str, Any]]
) -> str:
    """Answer what a run stopped on; the session goes on in the new run whose id comes back."""
    response = await client.request(
        "POST",
        f"/conversations/{conversation_id}/runs/{run_id}/answers",
        json={"answers": answers},
        timeout=httpx.Timeout(30.0, read=SEND_READ_TIMEOUT_SECONDS),
    )
    return response.json()["run_id"]


async def wait(client: LemmaClient, conversation_id: str, run_id: str, timeout: float) -> RunResult:
    """The stored result once the run stops, or after ``timeout``. The stream wakes it, and gives
    the reason when the run failed. Once a reason is known, network failures and Lemma's own (5xx)
    errors are retried here, so that it is not lost with them."""
    deadline = time.monotonic() + timeout
    reason: str | None = None
    while True:
        try:
            current = await result(client, conversation_id, run_id)
        except (httpx.TransportError, ServerError):
            if reason is None:
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return RunResult(RUNNING, None, reason=reason)
            await asyncio.sleep(min(POLL_SECONDS, remaining))
            continue
        remaining = deadline - time.monotonic()
        if current.outcome != RUNNING or remaining <= 0:
            return current.with_reason(reason)
        started = time.monotonic()
        try:
            async with asyncio.timeout(remaining):
                reason = await _follow_stream(client, conversation_id, run_id) or reason
        except TimeoutError:
            continue
        except (httpx.TransportError, LemmaError):
            pass
        if time.monotonic() - started < MIN_STREAM_SECONDS:
            await asyncio.sleep(min(POLL_SECONDS, max(0.0, deadline - time.monotonic())))


async def wait_window(
    client: LemmaClient,
    conversation_id: str,
    run_id: str,
    window: float,
    *,
    chunk_seconds: float = CHUNK_SECONDS,
    retry_seconds: float = RETRY_SECONDS,
    wait_fn: Callable[[LemmaClient, str, str, float], Awaitable[RunResult]] = wait,
    should_stop: Callable[[], bool] | None = None,
) -> RunResult:
    """Follow a run in chunks across ``window`` seconds, retrying network failures and Lemma's
    own (5xx) errors; any other failure is raised at once. A reason read in one chunk is kept for
    the next."""
    if window <= 0:
        return await wait_fn(client, conversation_id, run_id, 0.0)
    deadline = time.monotonic() + window
    checked = False
    reason: str | None = None
    while (remaining := deadline - time.monotonic()) > 0:
        if should_stop is not None and should_stop():
            return RunResult(RUNNING, None, reason=reason)
        try:
            ended = await wait_fn(client, conversation_id, run_id, min(remaining, chunk_seconds))
        except (httpx.TransportError, ServerError):
            checked = False
            await asyncio.sleep(min(retry_seconds, max(0.0, deadline - time.monotonic())))
            continue
        ended = ended.with_reason(reason)
        if ended.outcome != RUNNING:
            return ended
        reason = ended.reason
        # Still running with a reason means the run failed and its stored result is behind or
        # unread, so it is worth one last look when the window closes.
        checked = reason is None
    if not checked and (should_stop is None or not should_stop()):
        with contextlib.suppress(httpx.TransportError, ServerError):
            return (await wait_fn(client, conversation_id, run_id, 0.0)).with_reason(reason)
    return RunResult(RUNNING, None, reason=reason)


async def _follow_stream(client: LemmaClient, conversation_id: str, run_id: str) -> str | None:
    """Follow the session's stream until it closes; why ``run_id`` failed, if the stream said so.
    RUN_ERROR names no run, and the stream may be a later run's, so it counts only after the
    RUN_STARTED of ``run_id``, which opens that run's stream."""
    timeout = httpx.Timeout(30.0, read=STREAM_READ_TIMEOUT_SECONDS)
    async with client.stream(
        "GET",
        f"/conversations/{conversation_id}/run/stream",
        params={"types": STREAM_TYPES},
        timeout=timeout,
    ) as response:
        ours = False
        async for line in response.aiter_lines():
            event = _event(line)
            if event.get("type") == "RUN_STARTED":
                ours = event.get("runId") == run_id
            elif event.get("type") == "RUN_ERROR" and ours:
                return _reason(event.get("message"))
    return None


def _event(line: str) -> dict[str, Any]:
    """The event on one line of the stream, empty for any other line."""
    if not line.startswith("data:"):
        return {}
    try:
        event = json.loads(line.removeprefix("data:"))
    except ValueError:
        return {}
    return event if isinstance(event, dict) else {}


def _reason(message: Any) -> str | None:
    """Lemma's message as one line of bounded length, since it is shown to the agent as data."""
    if not isinstance(message, str):
        return None
    text = " ".join("".join(c if c.isprintable() else " " for c in message).split())
    if len(text) > MAX_REASON_CHARS:
        text = text[: MAX_REASON_CHARS - 1] + "…"
    return text or None
