"""The start-up hook that tells the user about runs that ended with nobody following them, such as
while Claude Code was closed. ``scripts/catch-up`` starts it only when a record says there may be
one. Whatever goes wrong, it says nothing to the user and leaves the run for the next start."""

import asyncio
import contextlib
import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx

from .auth import Session
from .client import LemmaClient
from .client.runs import RUNNING, result
from .config import (
    ENVIRONMENTS_DIRNAME,
    Target,
    data_dir,
    resolve_target,
    state_dir,
    write_json_atomic,
)
from .errors import LemmaError, NotFoundError
from .wake import (
    SAFE_ID,
    _read_state,
    _say,
    _state_lock,
    finished_line,
    forget,
    is_held,
    is_watched,
    remove_old,
    watchers_dir,
)

MAX_RUNS = 20
CHECK_SECONDS = 4.0
LOCK_SECONDS = 3.0
SIGN_IN_TIMEOUT = httpx.Timeout(8.0, connect=3.0)
ENDINGS = {
    "answered": "ended with an answer",
    "waiting_for_input": "needs your input",
    "no_answer": "ended without an answer",
}


@dataclass(frozen=True)
class Ended:
    conversation_id: str
    run_id: str
    outcome: str
    started_at: float


def _is_untold(path: Path, state: dict[str, Any], project: str) -> bool:
    run_id = state.get("run_id")
    return (
        state.get("told") is False
        and state.get("project") == os.path.realpath(project)
        and isinstance(state.get("started_at"), int | float)
        and isinstance(run_id, str)
        and SAFE_ID.fullmatch(run_id) is not None
        and not is_watched(path)
        and not is_held(path.parent, path.stem, run_id)
    )


def untold(root: Path, project: str) -> list[Ended]:
    """The newest runs started in ``project`` that nobody was told about or is following. Whether
    they ended is not known yet, so their outcome is still running."""
    found = []
    for path in root.glob("*.json"):
        state = _read_state(path)
        if _is_untold(path, state, project):
            found.append(Ended(path.stem, state["run_id"], RUNNING, state["started_at"]))
    return sorted(found, key=lambda run: run.started_at, reverse=True)[:MAX_RUNS]


async def _check(client: LemmaClient, root: Path, run: Ended) -> Ended:
    try:
        async with asyncio.timeout(CHECK_SECONDS):
            now = await result(client, run.conversation_id, run.run_id)
    except NotFoundError:
        path = root / f"{run.conversation_id}.json"
        with contextlib.suppress(OSError), _state_lock(path):  # else it is tried again next time
            if _read_state(path).get("run_id") == run.run_id:  # not a newer run
                forget(path)
        return run
    except Exception as e:
        print(f"lemma-catch-up: {run.run_id} was not read: {e!r}", file=sys.stderr)
        return run
    return replace(run, outcome=now.outcome)


async def catch_up(
    client: LemmaClient, root: Path, project: str, *, say: Callable[[str], None] = _say
) -> None:
    waiting = untold(root, project)
    if not waiting:
        return
    # Outside the time limit on each run: a refresh cut off after the sign-in service replaced the
    # token would sign the user out. Its own timeouts are short.
    client.session.store.lock.timeout = LOCK_SECONDS
    try:
        await client.session.access_token()
    except Exception as e:
        print(f"lemma-catch-up: could not sign in: {e!r}", file=sys.stderr)
        return
    checked = await asyncio.gather(*(_check(client, root, run) for run in waiting))
    announce(client.target, root, project, [r for r in checked if r.outcome != RUNNING], say=say)


def announce(
    target: Target, root: Path, project: str, ended: list[Ended], *, say: Callable[[str], None]
) -> None:
    """Tell the user and Claude about each run nobody has told meanwhile, then record it as told.
    The records stay locked throughout, so of two windows opened together only one tells."""
    with contextlib.ExitStack() as locks:
        mine: list[tuple[Path, Ended]] = []
        for run in sorted(ended, key=lambda run: run.conversation_id):
            path = root / f"{run.conversation_id}.json"
            try:
                locks.enter_context(_state_lock(path))
            except OSError:  # held by another process for too long
                continue
            state = _read_state(path)
            if state.get("run_id") == run.run_id and _is_untold(path, state, project):
                mine.append((path, run))
        if not mine:
            return
        say(_output(target, [run for _, run in mine]))
        for path, _ in mine:
            write_json_atomic(
                path, {**_read_state(path), "done": True, "watcher": None, "told": True}
            )


def _output(target: Target, ended: list[Ended]) -> str:
    shown, context = [], []
    for run in sorted(ended, key=lambda run: run.started_at):
        started = time.strftime("%d %b, %H:%M", time.localtime(run.started_at))
        ending = ENDINGS.get(run.outcome, "ended")
        url = target.conversation_url(run.conversation_id)
        shown.append(f"The Lemma run started {started} {ending}: {url}")
        context.append(finished_line(run.conversation_id, run.run_id, run.outcome))
    context.append("The user has been shown that this happened, not what Lemma answered.")
    return json.dumps(
        {
            "systemMessage": "\n".join(shown),
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": "\n".join(context),
            },
        }
    )


def main() -> None:
    # Every environment's, as any untold run there makes scripts/catch-up start this.
    for root in (data_dir(), *(data_dir() / ENVIRONMENTS_DIRNAME).glob("*")):
        remove_old(watchers_dir(root))
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if not project:
        return
    try:
        target = resolve_target(refresh=False)
    except LemmaError:
        return
    home = state_dir(target)

    async def run() -> None:
        sign_in = httpx.AsyncClient(timeout=SIGN_IN_TIMEOUT)
        session = Session(target, home, interactive=False, http=sign_in)
        await catch_up(LemmaClient(session), watchers_dir(home), project)

    asyncio.run(run())
