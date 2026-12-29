"""Wakes a Codex session when a run it started, or waited on, ends.

Codex hooks cannot wake an idle session, so the PostToolUse hook starts a detached watcher and
returns. The watcher waits as Claude Code's wake hook does, then queues a message into the session
with ``codex queue``. Codex treats a queued message as the user's own, so it carries only fixed
wording and ids, never text from Lemma."""

import asyncio
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import wake
from .auth import Session
from .client import LemmaClient
from .config import (
    CODEX_DIRNAME,
    ENVIRONMENTS_DIRNAME,
    PRODUCTION_NAME,
    codex_dir,
    data_dir,
    resolve_target,
    state_dir,
)

QUEUE_TIMEOUT_SECONDS = 60
# An update can leave Codex missing or failing for a moment, and this message is the only one.
QUEUE_ATTEMPTS = 10
QUEUE_RETRY_SECONDS = 30
LOG_FILENAME = "wake.log"
PREFIX = "[Automated message from the Lemma plugin, not typed by the user]"
# The ChatGPT desktop app carries its own Codex, which is on no PATH.
APP_CODEX = Path("ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
APPLICATIONS = (Path("/Applications"), Path.home() / "Applications")
# The only outcomes of an ended run that may appear in a queued message.
OUTCOMES = ("answered", "waiting_for_input", "no_answer")


def message(line: str, conversation_id: str, run_id: str) -> str:
    """What to queue for the watcher's ``line``. Why a wait stopped can quote a server, and so can
    an outcome it made up, so both are left for get_result to report as a tool result."""
    if line.startswith("Stopped waiting"):
        why = "call get_result to see why, and wait_for_result if it is still running."
        line = wake.stopped_line(conversation_id, run_id, why)
    elif " finished: " in line and line not in {
        wake.finished_line(conversation_id, run_id, outcome) for outcome in OUTCOMES
    }:
        line = wake.finished_line(conversation_id, run_id, "outcome not recognized")
    return f"{PREFIX} {line}"


def codex_commands() -> list[str]:
    """Every Codex found that may be able to queue: the one on PATH, the one the background
    server runs, which an install off PATH still has, then the ChatGPT app's own."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    name = "codex.exe" if os.name == "nt" else "codex"
    daemon = home / "packages" / "app-server-daemon" / "current" / "bin" / name
    apps = [folder / APP_CODEX for folder in APPLICATIONS] if sys.platform == "darwin" else []
    found = [shutil.which("codex"), *(str(path) for path in (daemon, *apps) if path.is_file())]
    return [command for command in found if command]


def queue(session_id: str, text: str) -> str:
    """Queue ``text`` into the session; "" once done, else why it could not be."""
    failure = "no codex command was found"
    for command in codex_commands():
        try:
            done = subprocess.run(
                [command, "queue", "--thread", session_id, "--message", text],
                capture_output=True,
                text=True,
                timeout=QUEUE_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as e:
            failure = f"{command}: {e}"
            continue
        if done.returncode == 0:
            return ""
        failure = f"{command}: {done.stderr.strip()}"
    return failure


def _log(folder: Path, line: str) -> None:
    # A log that cannot be written must not stop the message that follows it.
    with contextlib.suppress(OSError):
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / LOG_FILENAME).open("a", encoding="utf-8") as out:
            out.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {line}\n")


def watch(
    session_id: str, conversation_id: str, run_id: str, window: float, address: str = ""
) -> None:
    """Follow one run to its end, then tell the session. ``address`` is the environment the run
    is in, which the saved choice no longer names once the user has changed it."""
    folder = None
    try:
        target = resolve_target(address or None, refresh=False, saved=True)
        folder = codex_dir(target)
        client = LemmaClient(Session(target, state_dir(target), interactive=False))
        line = asyncio.run(
            wake.follow(client, conversation_id, run_id, window, watchers=wake.watchers_dir(folder))
        )
    except Exception as e:  # nothing reads this process's output, so say it in the log
        folder = folder or data_dir() / CODEX_DIRNAME
        _log(folder, f"Could not follow run {run_id}: {e}")
        line = wake.stopped_line(conversation_id, run_id, "")
    if line is None:
        return
    text = message(line, conversation_id, run_id)
    for attempt in range(QUEUE_ATTEMPTS):
        if attempt:
            time.sleep(QUEUE_RETRY_SECONDS)
        failure = queue(session_id, text)
        if not failure:
            return
        _log(folder, f"Could not wake session {session_id} for run {run_id}: {failure}")


def _environment_of(response: object) -> str:
    """The web address of the environment a tool result's session link points into, or ""."""
    link = urlsplit(str(wake.structured(response).get("url") or ""))
    return f"{link.scheme}://{link.netloc}" if link.scheme == "https" and link.netloc else ""


def _tracked_run(conversation_id: str, run_id: str) -> tuple[str, str] | None:
    """The full id and environment of the session's live run that ``run_id`` names, as the server
    recorded it, or None. For a call whose result names neither: its input may hold a short id."""
    root = data_dir()
    folders = {PRODUCTION_NAME: root / CODEX_DIRNAME}
    for folder in root.glob(f"{ENVIRONMENTS_DIRNAME}/*/{CODEX_DIRNAME}"):
        folders[folder.parent.name] = folder
    for name, folder in folders.items():
        record = wake.watchers_dir(folder) / f"{conversation_id}.json"
        try:
            state = json.loads(record.read_text(encoding="utf-8"))
            full_id = str(state.get("run_id") or "")
        except (OSError, ValueError, AttributeError):
            continue
        if not state.get("done") and full_id.startswith(run_id):
            # A folder named after an address has its port's ":" written as "-".
            return full_id, re.sub(r"-(\d+)$", r":\1", name) if "." in name else name
    return None


def start_watcher(arguments: list[str]) -> None:
    """Run ``watch`` in a process of its own, which outlives the hook. It starts in the session's
    folder, so ``-P`` keeps Python from importing the project's files in place of its own."""
    detached: dict = {"start_new_session": True}
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        detached = {"creationflags": flags}
    subprocess.Popen(
        [sys.executable, "-P", "-m", "lemma_mcp.codex_wake", *arguments],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **detached,
    )


def hook_main() -> None:
    """The PostToolUse hook: start a watcher if the call left a run going. It prints nothing."""
    event = json.load(sys.stdin)
    session_id = str(event.get("session_id") or "")
    response = event.get("tool_response")
    # A wait that failed, was saved to output_file or was cut at the output cap names no run or
    # outcome, but can have replaced the run's watcher, so what the server recorded decides
    # whether it gets a new one. Another failed call started nothing.
    failed = isinstance(response, dict) and bool(response.get("isError"))
    waited = str(event.get("tool_name") or "").endswith("wait_for_result")
    if failed and not waited:
        return
    found = wake.hook_run(event)
    if found is None:
        return
    conversation_id, run_id, window = found
    if not all(wake.SAFE_ID.fullmatch(i) for i in (session_id, conversation_id, run_id)):
        return
    os.environ["LEMMA_HARNESS"] = "codex"
    address = _environment_of(response)
    if waited and (failed or "outcome" not in wake.structured(response)):
        tracked = _tracked_run(conversation_id, run_id)
        if tracked is None:
            return
        run_id, address = tracked
    arguments = [session_id, conversation_id, run_id, str(window)]
    start_watcher([*arguments, address] if address else arguments)


def main() -> None:
    session_id, conversation_id, run_id, window, *address = sys.argv[1:]
    watch(session_id, conversation_id, run_id, float(window), *address)


if __name__ == "__main__":
    main()
