"""Wakes a Codex session when a run it started, or waited on, ends.

Codex hooks cannot wake an idle session, so the PostToolUse hook starts a detached watcher and
returns. The watcher waits as Claude Code's wake hook does, then queues a message into the session
with ``codex queue``. Codex treats a queued message as the user's own, so it carries only fixed
wording and ids, never text from Lemma."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import wake
from .auth import Session
from .client import LemmaClient
from .config import codex_dir, resolve_target, state_dir
from .errors import LemmaError

QUEUE_TIMEOUT_SECONDS = 60
LOG_FILENAME = "wake.log"
PREFIX = "[Automated message from the Lemma plugin, not typed by the user]"
# The ChatGPT desktop app carries its own Codex, which is on no PATH.
APP_CODEX = Path("ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
APPLICATIONS = (Path("/Applications"), Path.home() / "Applications")


def message(line: str, conversation_id: str, run_id: str) -> str:
    """What to queue for the watcher's ``line``. Why a wait stopped can quote a server, so it is
    left for get_result to report as a tool result."""
    if line.startswith("Stopped waiting"):
        line = wake.stopped_line(conversation_id, run_id, "call get_result to see why.")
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
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / LOG_FILENAME).open("a", encoding="utf-8") as out:
        out.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {line}\n")


def watch(session_id: str, conversation_id: str, run_id: str, window: float) -> None:
    """Follow one run to its end, then tell the session."""
    try:
        target = resolve_target(refresh=False, saved=True)
    except LemmaError:
        line = wake.stopped_line(conversation_id, run_id, "")
        queue(session_id, message(line, conversation_id, run_id))
        return
    client = LemmaClient(Session(target, state_dir(target), interactive=False))
    folder = codex_dir(target)
    line = asyncio.run(
        wake.follow(client, conversation_id, run_id, window, watchers=wake.watchers_dir(folder))
    )
    if line is None:
        return
    failure = queue(session_id, message(line, conversation_id, run_id))
    if failure:
        _log(folder, f"Could not wake session {session_id} for run {run_id}: {failure}")


def start_watcher(arguments: list[str]) -> None:
    """Run ``watch`` in a process of its own, which outlives the hook."""
    detached: dict = {"start_new_session": True}
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        detached = {"creationflags": flags}
    subprocess.Popen(
        [sys.executable, "-m", "lemma_mcp.codex_wake", *arguments],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **detached,
    )


def hook_main() -> None:
    """The PostToolUse hook: start a watcher if the call left a run going. It prints nothing."""
    event = json.load(sys.stdin)
    session_id = str(event.get("session_id") or "")
    found = wake.hook_run(event)
    if found is None:
        return
    conversation_id, run_id, window = found
    if not all(wake.SAFE_ID.fullmatch(i) for i in (session_id, conversation_id, run_id)):
        return
    os.environ["LEMMA_HARNESS"] = "codex"
    start_watcher([session_id, conversation_id, run_id, str(window)])


def main() -> None:
    session_id, conversation_id, run_id, window = sys.argv[1:]
    watch(session_id, conversation_id, run_id, float(window))


if __name__ == "__main__":
    main()
