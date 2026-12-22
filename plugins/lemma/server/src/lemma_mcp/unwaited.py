"""Lemma runs an Antigravity conversation started without a background wait on them yet, and the
Stop hook that keeps the agent from ending its turn until it starts one, since the wait is what
wakes it when the run ends."""

import json
import os
import re
import sys
from pathlib import Path

from .config import ENVIRONMENTS_DIRNAME, Target, data_dir, state_dir, write_json_atomic

SERVER_FILENAME = "server.json"
SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
CALLER_META_KEY = "antigravity.google/conversation_id"


def base() -> Path:
    """The folder every environment's runs are kept under."""
    plugin_data = os.environ.get("PLUGIN_DATA")
    return Path(plugin_data) if plugin_data else data_dir()


def directory(target: Target, root: Path | None = None) -> Path:
    return state_dir(target, root if root is not None else base()) / "unwaited"


def every_directory(root: Path | None = None) -> list[Path]:
    """Every environment's folder of runs. The hook reads them all, since the environment the
    server started in may no longer be the one saved, and an Antigravity conversation's id is
    its own whichever environment its runs are in."""
    top = root if root is not None else base()
    return [top / "unwaited", *sorted((top / ENVIRONMENTS_DIRNAME).glob("*/unwaited"))]


def _run_file(root: Path, caller: str, run_id: str) -> Path | None:
    if not (SAFE_ID.fullmatch(caller) and SAFE_ID.fullmatch(run_id)):
        return None
    return root / caller / f"{run_id}.json"


def record(root: Path, caller: str, conversation_id: str, run_id: str) -> None:
    path = _run_file(root, caller, run_id)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    # Only one run can be active per Lemma session, so supersede earlier ones for it.
    for existing in path.parent.glob("*.json"):
        if existing == path:
            continue
        try:
            item = json.loads(existing.read_text())
        except (OSError, ValueError):
            continue
        if item.get("conversation_id") == conversation_id:
            existing.unlink(missing_ok=True)
    path.write_text(json.dumps({"conversation_id": conversation_id, "run_id": run_id}))


def clear(root: Path, caller: str, run_id: str) -> None:
    path = _run_file(root, caller, run_id)
    if path is not None:
        path.unlink(missing_ok=True)


def pending(root: Path, caller: str) -> list[dict[str, str]]:
    if not SAFE_ID.fullmatch(caller):
        return []
    found = []
    for path in sorted((root / caller).glob("*.json")):
        try:
            found.append(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
    return found


def stop_reason(runs: list[dict[str, str]]) -> str:
    calls = "; ".join(
        f"conversation_id {run['conversation_id']}, run_id {run['run_id']}" for run in runs
    )
    return (
        "A Lemma run you started is still going, and nothing will tell you when it ends. "
        f"Call wait_for_result now for each of these: {calls}. It waits in the background and "
        "wakes you when the run ends."
    )


def clear_everywhere(root: Path, caller: str, run_id: str) -> None:
    """Forget a run in every environment's folder under ``root``, so one started before the
    environment changed is not asked for again once the agent has tried to wait on it."""
    for folder in every_directory(root):
        clear(folder, caller, run_id)


def decide(event: dict, *roots: Path) -> dict[str, str]:
    """The Stop hook's answer: continue while a run has no wait on it, once per turn."""
    if event.get("continuationActive"):
        return {}
    caller = str(event.get("conversationId") or "")
    runs = [run for root in roots for run in pending(root, caller)]
    if not runs:
        return {}
    return {"decision": "continue", "reason": stop_reason(runs)}


def mark_serving(root: Path, serving: bool) -> None:
    """Record, as Antigravity's server starts, whether it has its tools. The hook reads this
    rather than the saved environment, which may have changed since the server started."""
    write_json_atomic(root / SERVER_FILENAME, {"serving": serving})


def is_serving(root: Path) -> bool:
    """Whether the server last started had its tools; yes when it left no record."""
    try:
        return json.loads((root / SERVER_FILENAME).read_text()).get("serving") is not False
    except (OSError, ValueError, AttributeError):
        return True


def main() -> None:
    event = json.load(sys.stdin)
    # A server that could not set up its environment has no wait_for_result to ask for.
    answer = decide(event, *every_directory()) if is_serving(base()) else {}
    print(json.dumps(answer), flush=True)
