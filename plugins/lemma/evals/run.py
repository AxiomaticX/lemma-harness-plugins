"""Run the requests in cases.toml against this checkout's plugin, with a stand-in for Lemma.

    uv run --project plugins/lemma/server python plugins/lemma/evals/run.py [eval options]

Options go to `claude plugin eval`, such as --tag offer --runs 5 --threshold 0.8. It runs on a
temporary copy of the plugin, changed in three ways:

- the instructions of the real server are added at session start, since the stand-in that
  `claude plugin eval` puts in place of an MCP server has none;
- the stand-in lists its tools with the real server's descriptions and inputs;
- the plugin's own hooks are left out, so nothing in a run can reach Lemma.
"""

import asyncio
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

from mcp import Client

from lemma_mcp.config import PRODUCTION
from lemma_mcp.server import App, build_server

EVALS = Path(__file__).resolve().parent
PLUGIN = EVALS.parent
# What Claude needs to start a job itself, so that offering Lemma first is a choice.
READ_ONLY = ["Read", "Glob", "Grep", "Skill"]
GRANTED = ["Bash", "Write", "Edit", "WebSearch", "WebFetch"]
MAX_TURNS = 25
EARLY_MAX_TURNS = 5
EARLY_TIMEOUT_SECONDS = 240
STOP_EARLY = "EVAL_LEMMA_STOP_EARLY"
TIMEOUT_SECONDS = 600


def copy_plugin(dest: Path) -> Path:
    """The plugin's tracked and new files, so a wording can be tried before it is committed."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=PLUGIN,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for name in filter(None, listed.split("\0")):
        if (PLUGIN / name).is_file():
            (dest / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(PLUGIN / name, dest / name)
    return dest


async def describe_server() -> tuple[str, dict]:
    """The instructions and tool list Claude Code gets from the server. Nothing is called on it,
    so it needs no client."""
    server = build_server(App(PRODUCTION, client=None, project_dir=None, open_browser=False))
    async with Client(server) as client:
        tools = (await client.list_tools()).model_dump(
            mode="json", by_alias=True, exclude_none=True
        )
    return server.instructions, {"tools": tools["tools"]}


def write_stand_in(plugin: Path) -> None:
    instructions, tools = asyncio.run(describe_server())
    mocks = plugin / "evals" / "mocks" / "lemma"
    mocked = {mock.stem for mock in mocks.glob("*.md")}
    tools["tools"] = [tool for tool in tools["tools"] if tool["name"] in mocked]
    if gone := mocked - {tool["name"] for tool in tools["tools"]}:
        sys.exit(f"evals/mocks/lemma answers tools the server no longer has: {sorted(gone)}")
    (mocks / "_tools.json").write_text(json.dumps(tools))
    (plugin / "instructions.md").write_text(
        f"# MCP Server Instructions\n\n## plugin:lemma:lemma\n{instructions}\n"
    )
    show = {"type": "command", "command": 'cat "${CLAUDE_PLUGIN_ROOT}/instructions.md"'}
    why = "Claude started the job itself."
    deny = {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": why,
    }
    end = json.dumps({"continue": False, "stopReason": why, "hookSpecificOutput": deny})
    stop = {"type": "command", "command": f"[ -z \"${STOP_EARLY}\" ] || echo '{end}'"}
    hooks = {
        "hooks": {
            "SessionStart": [{"hooks": [show]}],
            "PreToolUse": [{"matcher": "WebSearch|WebFetch", "hooks": [stop]}],
        }
    }
    (plugin / "hooks" / "hooks.json").write_text(json.dumps(hooks))


def write_cases(plugin: Path) -> None:
    groups = tomllib.loads((EVALS / "cases.toml").read_text(encoding="utf-8"))
    for tag, group in groups.items():
        early = group.get("stop_early", False)
        graders = group.get("graders") or [{"name": tag, **group["grader"]}]
        requests = group.get("requests") or {
            name: groups["offer"]["requests"][name] for name in group["same_as_offer"]
        }
        for name, request in requests.items():
            folder = plugin / "evals" / f"{tag}-{name}"
            folder.mkdir()
            files = [str(plugin / "evals" / "fixtures" / f) for f in request.get("files", [])]
            (folder / "files.sh").write_text(f"cp {shlex.join(files)} .\n" if files else "")
            case = {
                "schema_version": "1.1",
                "name": folder.name,
                "tags": [tag],
                "context": {"scaffold_script": "files.sh"},
                "execution": {
                    "prompt": request["prompt"],
                    "max_turns": EARLY_MAX_TURNS if early else MAX_TURNS,
                    "env": {STOP_EARLY: "1"} if early else {},
                    "timeout_seconds": EARLY_TIMEOUT_SECONDS if early else TIMEOUT_SECONDS,
                    "allowed_tools": [*READ_ONLY, *GRANTED],
                },
                "graders": graders,
            }
            # JSON is YAML too.
            (folder / "case.yaml").write_text(json.dumps(case, indent=2))


def main() -> int:
    results = EVALS / "results" / time.strftime("%Y%m%d-%H%M%S")
    with tempfile.TemporaryDirectory(prefix="lemma-evals-") as temp:
        plugin = copy_plugin(Path(temp).resolve() / "lemma")
        write_stand_in(plugin)
        write_cases(plugin)
        command = ["claude", "plugin", "eval", str(plugin), "--trust-plugin", "--scaffold"]
        command += ["--ablation", "none", "--no-publish", "--output-dir", str(results)]
        command += ["--allow-tools", *GRANTED]
        return subprocess.run([*command, *sys.argv[1:]]).returncode


if __name__ == "__main__":
    sys.exit(main())
