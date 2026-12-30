"""Remind a PR author to run the evals when the PR changes what Claude reads about Lemma.

    python wording.py read PLUGIN > wording.json      in the environment of that plugin's server
    python wording.py remind BASE.json HEAD.json      prints the reminder, or nothing

Used by .github/workflows/wording-reminder.yml. It calls no model.
"""

import asyncio
import json
import sys
from pathlib import Path

from run import describe_server

REMINDER = """\
**This PR changes what Claude reads about Lemma**

Changed: {changed}

Please run the evals from the repo root and add the scores to the PR description. They use your \
Claude account, roughly 25 USD in total:

```bash
uv run --project plugins/lemma/server python plugins/lemma/evals/run.py --tag quiet consent \
--runs 5 -j 6 --threshold 1
uv run --project plugins/lemma/server python plugins/lemma/evals/run.py --tag offer ask files \
--runs 5 -j 6 --threshold 0.8
```

`offer` was already below 0.8 when the evals were added, so compare your scores with the ones in \
#48. See "Test the wording" in `CONTRIBUTING.md`.

This is a reminder only and does not block merging."""


def read(plugin: Path) -> dict[str, str]:
    """Each text Claude gets from the plugin, by the name the reminder gives it."""
    instructions, tools = asyncio.run(describe_server())
    texts = {"the server's instructions": instructions}
    for tool in tools["tools"]:
        texts[f"the `{tool['name']}` tool"] = json.dumps(tool, sort_keys=True)
    for skill in sorted(plugin.glob("skills/*/SKILL.md")):
        name = skill.relative_to(plugin).as_posix()
        texts[f"`{name}`"] = skill.read_text(encoding="utf-8")
    return texts


def remind(base: dict[str, str], head: dict[str, str]) -> str:
    changed = [name for name in {**head, **base} if base.get(name) != head.get(name)]
    return REMINDER.format(changed=", ".join(changed)) if changed else ""


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["read", plugin]:
            print(json.dumps(read(Path(plugin))))
        case ["remind", base, head]:
            print(remind(*(json.loads(Path(p).read_text()) for p in (base, head))), end="")
        case _:
            sys.exit(__doc__)
