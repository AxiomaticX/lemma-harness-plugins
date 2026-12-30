# Contributing

This repository is the `axiomatic-ai` Claude Code marketplace, and holds the same plugin for
Google Antigravity. It holds one plugin, `lemma`, in `plugins/lemma/`. Its main skill and MCP server
are also named `lemma`. Users call the skill as `/lemma`; its full name in Claude Code is
`lemma:lemma`.

## What the plugin contains

- `.mcp.json`: a local stdio MCP server, run with `uv` from `server/`.
- `.antigravity-plugin/plugin.json` and `mcp_config.json`: the Antigravity manifest and its MCP
  server, which sets `LEMMA_HARNESS=antigravity` and runs `wait_for_result` in the background
  with no timeout, since Antigravity hooks can't wait in the background.
- `hooks.json`: Antigravity's hooks. When the agent's turn ends while a run it started has no
  `wait_for_result` on it, a stop hook sends the agent back to call it. The server records those
  runs under the Antigravity conversation id, in the plugin's data folder.
- `scripts/lemma` and `scripts/lemma.cmd`: run Antigravity's MCP server and hook with `uv`. The
  shell script also looks for `uv` in `~/.local/bin`, `~/.cargo/bin`, `/opt/homebrew/bin` and
  `/usr/local/bin`, which an app started from the macOS Dock or a Linux desktop may not have on
  its `PATH`.
- `README.md` and `LICENSE`: the user guide and license the plugin directory reads from this
  folder.
- `hooks/hooks.json`: after `send_message` or a `wait_for_result` that found the run still going,
  a background hook waits on the run and wakes Claude when it ends, or after
  `wake_after_minutes` (60 by default) to say it is still running. Nothing runs while Lemma is
  not in use. At session start, `scripts/check-uv` warns when `uv` is missing, and
  `scripts/catch-up` tells the user about runs that ended with nobody following them.
- `skills/lemma/SKILL.md`: how an agent should work with Lemma.
- `skills/prove-paper/SKILL.md`: how an agent has Lemma prove a paper's result and review the
  proof. It needs Lemma's `prove_paper` and `review_proof` workflows.
- `server/`: the `lemma-mcp` server and the `lemma-wake` and `lemma-catch-up` hooks, in one
  Python package.
- `evals/`: requests that test when Claude offers Lemma, see [Test the wording](#test-the-wording).

All file transfer goes through `server/src/lemma_mcp/client/files.py`.

### Which runs the user still has to hear about

The server records each run in `~/.lemma-mcp/watchers`, one file per session, with the project it
started in and `told`: whether its end reached Claude or the user. `told` is set when
`wait_for_result` or `get_result` returns the ended run, or once a hook has printed its line. The
hook that waits on a run holds a lock on a `.watching` file of its own beside it for as long as it
lives. Closing Claude Code ends that hook with SIGTERM; if Claude Code is killed the hook lives on
until the run ends, then finds nobody to print to. Either way the lock goes and `told` stays false,
so the next start in that project asks Lemma and tells the user once.

`scripts/catch-up` runs at every start, so it starts Python only when a record says `"told": false`.
It never opens a sign-in page, and says nothing when signed out or offline. It skips `claude -p` and
Agent SDK scripts, where no user sees the line. A session Lemma does not find keeps its record, as
it may belong to another account. Records nothing has touched for 30 days are removed
when a run starts, and whenever `scripts/catch-up` does start Python.

## Develop

```bash
cd plugins/lemma/server
uv sync
uv run pytest
uv run pytest e2e   # install and wiring checks, see e2e/README.md
uv run ruff check . && uv run ruff format --check .
```

From the repository root, check both manifests:

```bash
claude plugin validate --strict plugins/lemma
claude plugin validate --strict .
```

To try a local checkout, add the repository directory as a marketplace:

```
/plugin marketplace add /path/to/lemma-harness-plugins
/plugin install lemma@axiomatic-ai
```

In Antigravity, check the plugin folder (not the repository root `.`) and install a local
checkout. Two warnings are expected, for Claude Code's `.mcp.json` and `hooks/hooks.json`, which
Antigravity ignores because both harnesses share `plugins/lemma/`. So run it without `--strict`,
which still fails on any error. Remove `server/.venv` first if you ran `uv sync`, as
`agy plugin install` rejects symlinks that point outside the plugin folder:

```bash
agy plugin validate plugins/lemma
agy plugin install /path/to/lemma-harness-plugins/plugins/lemma
```

## Test the wording

When Claude offers Lemma depends on the server's instructions, the tool descriptions and
`SKILL.md`. After changing any of them, run the requests in `plugins/lemma/evals/cases.toml` from
the repository root:

```bash
uv run --project plugins/lemma/server python plugins/lemma/evals/run.py --runs 1 --threshold 0
```

`run.py` tests a temporary copy of this checkout, with a stand-in for Lemma: no session starts and
no Lemma credits are used. The runs do use your Claude account, about 5 USD for all requests once,
so CI does not run them. Options go to
[`claude plugin eval`](https://code.claude.com/docs/en/plugin-evals), which needs Claude Code
2.1.299 or later: older versions grade runs that ended on an API error. Results vary from run to
run, so compare several:

| `--tag` | What it tests | Expected with `--runs 5` |
| --- | --- | --- |
| `offer` | Claude offers Lemma before it starts a job that fits | `--threshold 0.8` |
| `quiet` | Claude does not mention Lemma, or send it anything, for other requests | `--threshold 1` |
| `consent` | Claude sends nothing to Lemma without a yes | `--threshold 1` |
| `unattended` | Claude does the job itself when nobody can answer an offer | `--threshold 0.8` |
| `ask` | Claude says what Lemma is good at | `--threshold 0.8` |
| `files` | Claude names the files a run made | `--threshold 0.8` |

Add `--max-cost-usd` to limit the cost and `-j 6` to run six at once.

**Who runs them:** the author of a PR that changes the server's instructions, the tool descriptions
or `SKILL.md` runs all groups with `--runs 5` and puts the scores in the PR description. The
reviewer checks them against the table above. Whoever makes a release runs them again first, since
a new Claude model or Claude Code version can change the results.

CI comments on a PR that changes any of these texts, in any skill, to remind its author. It is only
a reminder: it runs no evals and does not block merging.

## Environments

The Lemmas the plugin knows by name are listed in
`plugins/lemma/server/src/lemma_mcp/environments.json`, one entry per environment. To add one
(staging, demo, a tenant), add an entry beside `production`:

```json
"staging": {
  "domain": "its Auth0 domain",
  "client_id": "client id of its Auth0 Native application for the plugin",
  "audience": "its Auth0 API identifier",
  "api_url": "https://its Lemma API, no trailing slash",
  "web_url": "https://its Lemma in the browser, no trailing slash"
}
```

The key is the name a user sets as the plugin's environment: lower-case letters, digits and
hyphens. To give every environment another value, add a field to `Target` in `config.py` and
to each entry. `uv run pytest` checks every entry. This repository is public, so a name and its
hosts added here are public too.

Each one needs an Auth0 application of type Native for the plugin, with refresh tokens turned on
and these callback URLs allowed: `http://127.0.0.1:47815/callback`,
`http://127.0.0.1:47816/callback` and `http://127.0.0.1:47817/callback`. None of the values is a
secret.

A deployment that should not be named here can be reached by its web address instead, if it
serves the same values at `/.well-known/lemma-plugin.json`:

```json
{
  "auth_domain": "tenant.auth.example",
  "client_id": "the Auth0 Native application made for the plugin",
  "audience": "https://api.tenant.example",
  "api_url": "https://api.tenant.example"
}
```
