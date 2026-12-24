"""Which part of Codex started the server, which decides whether a finished run can wake it.

ChatGPT desktop app chats start plugin servers from ``codex exec-server`` and do not run the
plugin's hooks, so nothing starts the watcher that would send the wake-up. The CLI starts them from
``codex app-server``, where the hooks run."""

import os
import subprocess

# The server is started by uv, which Codex starts, so Codex is a few processes up at most.
MAX_ANCESTORS = 4


def _parent_and_command(pid: int) -> tuple[int, list[str]] | None:
    try:
        listed = subprocess.run(
            ["ps", "-ww", "-o", "ppid=,command=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.split()
        return int(listed[0]), listed[1:]
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def started_by_exec_server(pid: int | None = None) -> bool:
    """Whether a ``codex exec-server`` is above this process. False when it cannot be told, as on
    Windows, which has no ``ps``."""
    current = os.getppid() if pid is None else pid
    for _ in range(MAX_ANCESTORS):
        found = _parent_and_command(current) if current > 1 else None
        if found is None:
            return False
        current, command = found
        if "exec-server" in command and any("codex" in part.lower() for part in command):
            return True
    return False
