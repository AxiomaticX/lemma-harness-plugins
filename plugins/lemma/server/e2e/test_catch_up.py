"""A real Claude Code, closed while a Lemma run is going and opened again, announces the result
once. Claude's model and Lemma are local stand-ins: no account, no cost, no Lemma session."""

import contextlib
import fcntl
import json
import os
import pty
import re
import shutil
import struct
import subprocess
import sys
import termios
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from plugin_files import clean_copy, tool_name
from stand_ins import Lemma, Model

from lemma_mcp import wake

API_KEY = "sk-ant-stand-in-0000000000000000"
ESCAPES = re.compile(r"\x1b(\[[0-9;?<>=]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\)|[@-Z\\-_])")


def wait_until(what: str, done: Callable[[], object], seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < deadline, f"Timed out waiting until {what}"
        time.sleep(0.1)


class Window:
    """Claude Code in a terminal of its own."""

    def __init__(self, plugin: Path, project: Path, env: dict[str, str]) -> None:
        self._terminal, inner = pty.openpty()
        fcntl.ioctl(inner, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))
        self._raw = b""
        self.process = subprocess.Popen(
            ["claude", "--plugin-dir", str(plugin), "--allowedTools", tool_name("*")],
            cwd=project, env=env, stdin=inner, stdout=inner, stderr=inner, start_new_session=True,
        )  # fmt: skip
        os.close(inner)
        threading.Thread(target=self._read, daemon=True).start()
        wait_until("Claude Code shows its prompt", lambda: self.shows("❯"))

    def _read(self) -> None:
        with contextlib.suppress(OSError):  # the terminal closes with Claude Code
            while data := os.read(self._terminal, 65536):
                self._raw += data

    def shows(self, text: str) -> bool:
        """Whether ``text`` was printed. Without spaces, which a terminal may draw as moves."""
        printed = ESCAPES.sub("", self._raw.decode(errors="replace"))
        return "".join(text.split()) in "".join(printed.split())

    def type(self, text: str) -> None:
        os.write(self._terminal, text.encode())
        time.sleep(0.5)  # Enter sent along with the text would count as pasted
        os.write(self._terminal, b"\r")

    def close(self, how: str = "exit") -> None:
        if how == "exit":
            self.type("/exit")
        else:
            self.process.kill()
        self.process.wait(timeout=30)
        os.close(self._terminal)


@pytest.fixture
def lemma(tmp_path: Path) -> Iterator[Lemma]:
    with Lemma(tmp_path) as lemma:
        yield lemma
        lemma.outcome = "answered"  # lets a waiter that outlived its window end


@pytest.fixture
def model() -> Iterator[Model]:
    with Model(tool_name("create_conversation"), {"content": "go", "mode": "act"}) as model:
        yield model


@pytest.fixture
def open_window(tmp_path: Path, lemma: Lemma, model: Model) -> Iterator[Callable[[], Window]]:
    """Opens Claude Code in one project, with its own home and settings and the plugin pointed at
    the stand-in for Lemma."""
    plugin = clean_copy(tmp_path / "checkout")
    listed = plugin / "server" / "src" / "lemma_mcp" / "environments.json"
    listed.write_text(json.dumps({"production": lemma.environment}))
    subprocess.run(
        ["uv", "sync", "--frozen", "--no-dev", "--quiet", "--project", str(plugin / "server")],
        check=True,
    )
    home, project, data = tmp_path / "home", tmp_path / "project", tmp_path / "data"
    for folder in (home, project, data):
        folder.mkdir()
    (data / "token-production.json").write_text(json.dumps({"refresh_token": "rt"}))
    accepted = {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}
    (home / ".claude.json").write_text(
        json.dumps(
            {
                "hasCompletedOnboarding": True,
                "theme": "dark",
                "customApiKeyResponses": {"approved": [API_KEY[-20:]], "rejected": []},
                "projects": {str(project.resolve()): accepted},
            }
        )
    )
    env = {
        "PATH": os.environ["PATH"],
        "TERM": "xterm-256color",
        "LANG": "en_US.UTF-8",
        "HOME": str(home),
        "CLAUDE_CONFIG_DIR": str(home),
        "ANTHROPIC_BASE_URL": f"http://{model.host}",
        "ANTHROPIC_API_KEY": API_KEY,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "ENABLE_TOOL_SEARCH": "false",  # list the plugin's tools in every request
        "BROWSER": f"{shutil.which('true')} %s",
        "LEMMA_DATA_DIR": str(data),
        "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
        "SSL_CERT_FILE": str(lemma.ca_bundle),
    }
    windows: list[Window] = []

    def opened() -> Window:
        windows.append(Window(plugin, project, env))
        return windows[-1]

    yield opened
    for window in windows:
        window.process.kill()


@pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX terminal")
@pytest.mark.parametrize("how", ["exit", "killed"])
def test_a_run_that_ends_while_claude_is_closed_is_announced_once(
    how: str, open_window: Callable[[], Window], lemma: Lemma, model: Model, tmp_path: Path
):
    watchers = wake.watchers_dir(tmp_path / "data")

    def followed() -> bool:
        return any(wake.is_watched(path) for path in watchers.glob("*.json"))

    window = open_window()
    wait_until("the plugin's tools are there", lambda: _start_run(window, lemma), 60)
    wait_until("the background hook follows the run", followed)
    window.close(how)
    lemma.outcome = "answered"
    # Closed normally, the hook goes with the window. Killed, it goes on until the run ends.
    wait_until("nothing follows the run", lambda: not followed())

    (session,) = lemma.started
    announced = f"with an answer: https://{lemma.host}/en/lemma/{session}"
    again = open_window()
    wait_until("the user sees the result, before typing anything", lambda: again.shows(announced))
    assert f"in session {session} finished: answered" in _ask(again, model)
    again.close()

    later = open_window()
    assert session not in _ask(later, model)
    assert not later.shows(announced)
    later.close()


def _start_run(window: Window, lemma: Lemma) -> bool:
    """Ask for a run; False when the plugin's server had not connected yet, to ask again."""
    window.type(Model.START)
    with contextlib.suppress(AssertionError):
        wait_until("a run started", lambda: lemma.started, 2)
    return bool(lemma.started)


def _ask(window: Window, model: Model) -> str:
    """Send a message and return all that Claude was given with it."""
    before = len(model.requests)
    window.type("hello there")

    def asked() -> list[str]:
        return [r for r in model.requests[before:] if "hello there" in r]

    wait_until("Claude Code asks the model", asked)
    return asked()[0]
