"""The background hook that wakes Claude when a run it started, or waited on, ends."""

import asyncio
import contextlib
import io
import json
import os
import re
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from filelock import FileLock

from .auth import Session
from .client import LemmaClient
from .client.runs import (
    CHUNK_SECONDS,
    RETRY_SECONDS,
    RUNNING,
    RunResult,
    result,
    wait,
    wait_window,
)
from .config import data_dir, resolve_target, state_dir, write_json_atomic
from .errors import LemmaError

DEFAULT_MINUTES = 60
MAX_MINUTES = 23 * 60
WAKE_CLAUDE = 2
SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
LOCK_TIMEOUT_SECONDS = 5
WATCHING_TIMEOUT_SECONDS = 1  # is_watched holds the lock for a moment to try it
HOLD_POLL_SECONDS = 1.0
KEEP_SECONDS = 30 * 24 * 3600

# The locks this process holds on the runs it follows. Nothing releases them: the system does when
# the process ends, however it ends, so a lock that is held means someone is still following.
_watching: dict[Path, FileLock] = {}


def watchers_dir(base: Path | None = None) -> Path:
    return (base or data_dir()) / "watchers"


def _state_file(root: Path, conversation_id: str) -> Path | None:
    if not SAFE_ID.fullmatch(conversation_id):
        return None
    return root / f"{conversation_id}.json"


def _read_state(path: Path) -> dict[str, Any]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _state_lock(path: Path) -> FileLock:
    path.parent.mkdir(parents=True, exist_ok=True)
    return FileLock(path.with_suffix(".lock"), timeout=LOCK_TIMEOUT_SECONDS)


def _origin(state: dict[str, Any], run_id: str) -> dict[str, Any]:
    """Where and when ``run_id`` started and whether its end was told, as far as recorded."""
    if state.get("run_id") != run_id:
        return {}
    return {key: state[key] for key in ("project", "started_at", "told") if key in state}


def track_started(
    root: Path, conversation_id: str, run_id: str, project: str | Path | None = None
) -> None:
    """Record ``run_id`` as the session's active run, superseding any earlier watcher. With the
    ``project`` it was started in, the user is told at a later start there if it ends unheard."""
    path = _state_file(root, conversation_id)
    if path is None:
        return
    with _state_lock(path):
        origin = _origin(_read_state(path), run_id)
        if not origin and project is not None:
            origin = {"project": os.path.realpath(project), "started_at": time.time()}
        if origin:
            origin["told"] = False
        write_json_atomic(path, {"run_id": run_id, "done": False, "watcher": None, **origin})
    remove_old(root)


def remove_old(root: Path) -> None:
    """Remove the records nothing has touched for a month, so they don't pile up."""
    for path in root.glob("*.json"):
        with contextlib.suppress(OSError):
            if time.time() - path.stat().st_mtime > KEEP_SECONDS:
                forget(path)


def forget(path: Path) -> None:
    """Remove a session's files, its lock last: whoever waits for that then starts anew."""
    for each in (path, *_watching_files(path), path.with_suffix(".lock")):
        with contextlib.suppress(OSError):  # Windows keeps a file that is open
            each.unlink(missing_ok=True)


def mark_done(root: Path, conversation_id: str, run_id: str, *, told: bool = True) -> None:
    """Dismiss any watcher for ``run_id`` once its outcome is known, without clobbering a newer
    run. ``told=False`` when Claude has yet to hear of it."""
    path = _state_file(root, conversation_id)
    if path is None:
        return
    with _state_lock(path):
        state = _read_state(path)
        if state and state.get("run_id") != run_id:
            return
        origin = _origin(state, run_id) | ({"told": True} if told else {})
        write_json_atomic(path, {"run_id": run_id, "done": True, "watcher": None, **origin})


def _watching_files(path: Path) -> list[Path]:
    return list(path.parent.glob(f"{path.stem}.*.watching"))


def _start_watching(path: Path, token: str) -> None:
    """Hold a lock for as long as this process lives, to show that it follows the run. The file is
    its own, as a watcher this one supersedes may hold an earlier one for minutes more."""
    for earlier in _watching_files(path):
        with contextlib.suppress(OSError):  # Windows keeps a file that is open
            earlier.unlink(missing_ok=True)
    watching = path.with_suffix(f".{token}.watching")
    with contextlib.suppress(OSError):
        lock = FileLock(watching, timeout=WATCHING_TIMEOUT_SECONDS)
        lock.acquire()
        _watching[watching] = lock


def is_watched(path: Path) -> bool:
    """Whether a live process, in this window or another, is following the session's run."""
    for watching in _watching_files(path):
        try:
            with FileLock(watching, timeout=0):
                pass
        except OSError:
            return True
    return False


def claim(root: Path, conversation_id: str, run_id: str, token: str) -> bool:
    """Claim watcher ownership for ``run_id``, returning False if it already ended or was
    superseded."""
    path = _state_file(root, conversation_id)
    if path is None:
        return True
    with _state_lock(path):
        state = _read_state(path)
        if state.get("run_id") == run_id and state.get("done"):
            return False
        if state.get("run_id") not in (None, run_id) and not state.get("done"):
            return False
        claimed = {"run_id": run_id, "done": False, "watcher": token, **_origin(state, run_id)}
        if state.get("run_id") == run_id and "held_until" in state:
            claimed["held_until"] = state["held_until"]
        write_json_atomic(path, claimed)
        _start_watching(path, token)
        return True


def hold(root: Path, conversation_id: str, run_id: str, seconds: float) -> None:
    """Keep the watcher for ``run_id`` quiet for ``seconds`` while a foreground wait covers the
    same run. The watcher keeps its ownership, and a different or finished run is untouched."""
    path = _state_file(root, conversation_id)
    if path is None:
        return
    with _state_lock(path):
        state = _read_state(path)
        if state.get("run_id") != run_id or state.get("done"):
            return
        write_json_atomic(path, {**state, "held_until": time.time() + seconds})


def release(root: Path, conversation_id: str, run_id: str) -> None:
    """End a hold on ``run_id``, so its watcher speaks again if the run is still its own."""
    path = _state_file(root, conversation_id)
    if path is None:
        return
    with _state_lock(path):
        state = _read_state(path)
        if state.get("run_id") != run_id or "held_until" not in state:
            return
        del state["held_until"]
        write_json_atomic(path, state)


def is_held(root: Path, conversation_id: str, run_id: str) -> bool:
    """Whether a foreground wait is covering ``run_id`` right now. A hold expires on its own, so
    one left behind by a server that died cannot silence the watcher for good."""
    path = _state_file(root, conversation_id)
    if path is None:
        return False
    state = _read_state(path)
    until = state.get("held_until")
    return state.get("run_id") == run_id and isinstance(until, int | float) and until > time.time()


def is_current(root: Path, conversation_id: str, run_id: str, token: str) -> bool:
    """Whether this watcher is still the sole active watcher for ``run_id``."""
    path = _state_file(root, conversation_id)
    if path is None:
        return True
    state = _read_state(path)
    return state.get("run_id") == run_id and not state.get("done") and state.get("watcher") == token


def hook_run(event: dict[str, Any]) -> tuple[str, str, float] | None:
    """The run to follow and for how many seconds, or None when there is nothing to wait for."""
    tool_input = event.get("tool_input") or {}
    response = _structured(event.get("tool_response"))
    if response.get("outcome", RUNNING) != RUNNING:
        return None
    conversation_id = response.get("conversation_id") or tool_input.get("conversation_id")
    run_id = response.get("run_id") or tool_input.get("run_id")
    if not conversation_id or not run_id:
        return None
    minutes = int(tool_input.get("wake_after_minutes") or DEFAULT_MINUTES)
    return str(conversation_id), str(run_id), 60.0 * max(1, min(minutes, MAX_MINUTES))


def _structured(response: Any) -> dict[str, Any]:
    """A tool's result as a dict, whichever shape the hook input carries it in."""
    if isinstance(response, str):
        try:
            response = json.loads(response)
        except ValueError:
            return {}
    if isinstance(response, dict):
        if isinstance(response.get("structuredContent"), dict):
            return response["structuredContent"]
        if "content" in response:
            return _structured(response["content"])
        return response
    if isinstance(response, list):
        for block in response:
            if isinstance(block, dict) and block.get("type") == "text":
                found = _structured(block.get("text", ""))
                if found:
                    return found
    return {}


def finished_line(
    conversation_id: str, run_id: str, outcome: str, reason: str | None = None
) -> str:
    line = (
        f"Lemma run {run_id} in session {conversation_id} finished: {outcome}. "
        "Read it with get_result."
    )
    # Quoted, so Lemma's text cannot be read as part of this line, and escaped to ASCII, so
    # printing it cannot fail on a stdout that is not UTF-8 (Windows) and lose the wake-up.
    return f"{line} Lemma's reason: {json.dumps(reason)}" if reason else line


def still_running_line(conversation_id: str, run_id: str, seconds: float) -> str:
    return (
        f"Lemma run {run_id} in session {conversation_id} is still running after "
        f"{round(seconds / 60)} minutes. Call wait_for_result to keep waiting, with "
        "wake_after_minutes set higher if it will take hours."
    )


def stopped_line(conversation_id: str, run_id: str, why: str) -> str:
    return f"Stopped waiting for Lemma run {run_id} in session {conversation_id}: {why}"


async def follow(
    client: LemmaClient,
    conversation_id: str,
    run_id: str,
    window: float,
    *,
    watchers: Path | None = None,
) -> str | None:
    """The line to wake Claude with, or None when this watcher was superseded or dismissed.
    While a foreground wait_for_result covers the run, the watcher says nothing and waits for it
    to let go: that wait dismisses the watcher when it reports the run, so the watcher speaks
    only when the wait failed and left the run unreported."""
    token = uuid.uuid4().hex if watchers is not None else None
    if (
        watchers is not None
        and token is not None
        and not claim(watchers, conversation_id, run_id, token)
    ):
        return None
    should_stop = (
        (lambda: not is_current(watchers, conversation_id, run_id, token))
        if watchers is not None and token is not None
        else None
    )

    async def released() -> bool:
        """Wait for a foreground wait to let go; whether there was one to wait for."""
        waited = False
        while watchers is not None and is_held(watchers, conversation_id, run_id):
            waited = True
            await asyncio.sleep(HOLD_POLL_SECONDS)
        return waited

    def dismissed() -> bool:
        return should_stop is not None and should_stop()

    ended: RunResult | None = None
    failure = ""
    try:
        ended = await wait_window(
            client,
            conversation_id,
            run_id,
            window,
            chunk_seconds=CHUNK_SECONDS,
            retry_seconds=RETRY_SECONDS,
            wait_fn=wait,
            should_stop=should_stop,
        )
    except LemmaError as e:
        failure = str(e)
    except Exception:
        failure = "Lemma's reply could not be read."
    waited = await released()
    if dismissed():
        return None
    if waited and (ended is None or ended.outcome == RUNNING):
        # A hold can last minutes, so what was read before it may be stale: the run can have
        # finished meanwhile. Read it again before saying it is still running or was lost.
        try:
            now = await result(client, conversation_id, run_id)
        except Exception:
            now = None
        if dismissed():
            return None
        if now is not None and now.outcome != RUNNING:
            ended = now.with_reason(ended.reason if ended is not None else None)
    if ended is None:
        return stopped_line(conversation_id, run_id, failure)
    if ended.outcome != RUNNING:
        if watchers is not None:
            with contextlib.suppress(OSError):  # Claude still has to be woken
                mark_done(watchers, conversation_id, run_id, told=False)
        return finished_line(conversation_id, run_id, ended.outcome, ended.reason)
    return still_running_line(conversation_id, run_id, window)


def _say(line: str) -> None:
    print(line, flush=True)


def tell(
    root: Path, conversation_id: str, run_id: str, line: str, *, say: Callable[[str], None] = _say
) -> bool:
    """Say ``line`` to Claude, and only then record a finished run as told. False when Claude Code
    was killed: this process outlives it then, with nobody left to read what it prints. A record
    that cannot be written does not keep Claude from being woken: the next start tells it again.
    Nothing goes to stderr about it, as Claude Code would wake Claude with that instead."""
    try:
        say(line)
    except OSError:
        return False
    path = _state_file(root, conversation_id)
    if path is not None:
        with contextlib.suppress(OSError), _state_lock(path):
            state = _read_state(path)
            if state.get("run_id") == run_id and state.get("done"):
                write_json_atomic(path, {**state, "told": True})
    return True


def main() -> None:
    # Lemma's error text can hold any character, and a print that fails loses the wake-up.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    found = hook_run(json.load(sys.stdin))
    if found is None:
        return
    try:
        target = resolve_target(refresh=False)
    except LemmaError as e:
        print(stopped_line(found[0], found[1], str(e)), flush=True)
        sys.exit(WAKE_CLAUDE)
    home = state_dir(target)
    client = LemmaClient(Session(target, home, interactive=False))
    watchers = watchers_dir(home)
    line = asyncio.run(follow(client, *found, watchers=watchers))
    if line is None or not tell(watchers, found[0], found[1], line):
        return
    sys.exit(WAKE_CLAUDE)
