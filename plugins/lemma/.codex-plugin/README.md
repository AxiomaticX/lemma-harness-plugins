# Lemma for Codex

[Lemma](https://lemma.axiomatic.ai) is [Axiomatic AI](https://axiomatic.ai)'s agent for research
and computing in science and engineering. It works on its own machine, with its own tools, and
keeps a record of every step in a session you can open in the browser.

This plugin lets Codex hand work to Lemma: start a session, send it local files, wait for the run,
read Lemma's answer, and download the files it produced.

## Before you install

- **A Lemma account.** Sign up at [lemma.axiomatic.ai](https://lemma.axiomatic.ai).
- **Usage is charged to that account.** Every message Codex sends to Lemma starts a run, and each
  run costs the same as a message typed in the browser.
- **Codex** 0.180.0 or newer, and
  [`uv`](https://docs.astral.sh/uv/getting-started/installation/) on your `PATH`.

## Install

```bash
codex plugin marketplace add AxiomaticX/lemma-harness-plugins
codex plugin add lemma@axiomatic-ai
```

Then, in the Codex CLI, run `/hooks` and trust Lemma's hook. Without it, Codex is not told when a
run ends, and you have to ask it to check.

The ChatGPT desktop app reads the same installation as the CLI. Quit the app completely and open
it again after installing.

The first start installs the server's dependencies. If Lemma's tools are missing, wait a minute
and start a new session.

### Choose an environment

Most people use Lemma at `lemma.axiomatic.ai`, which is the `production` environment and the
default, and can skip this. If Axiomatic gave you another Lemma, set the environment to the name
Axiomatic gave you, such as `staging`, or to that Lemma's web address.

To set it while installing, write it to `codex.json` before Lemma first starts. On macOS or Linux:

```bash
mkdir -p ~/.lemma-mcp && echo '{"environment": "staging"}' > ~/.lemma-mcp/codex.json
```

On Windows, in PowerShell:

```powershell
New-Item -ItemType Directory -Force "$HOME\.lemma-mcp" | Out-Null
Set-Content "$HOME\.lemma-mcp\codex.json" '{"environment": "staging"}' -Encoding ascii
```

Keep `-Encoding ascii`: some PowerShell versions otherwise add a byte order mark, and the plugin
then ignores the file. If you set `LEMMA_DATA_DIR`, put `codex.json` in that folder instead.

To change it later, ask Codex, such as "set Lemma's environment to staging", or edit the file.
Then quit Codex or the ChatGPT app, open it again, and ask it to sign in to Lemma. Its reply names
the environment. To return to `lemma.axiomatic.ai`, set it to `production`. `LEMMA_ENV`, if set
where Codex starts, wins over the file.

## Use

Ask in your own words, such as "Ask Lemma to survey recent literature on perovskite solar cell
stability". The first use opens your browser to sign in.

Runs take minutes to hours. What happens when one ends depends on where you use Codex:

| Where | When a run ends |
|---|---|
| Codex CLI | A message arrives in the session on its own, and Codex reports the answer. |
| ChatGPT desktop app chat | Codex waits for the run in the same turn, then reports the answer. |
| `codex exec` | It ends before the run does, so ask Codex to wait. |

**In the Codex CLI**, you can keep working or leave the session idle. The message is marked
"Automated message from the Lemma plugin". This needs Lemma's hook trusted in `/hooks`.

**In a ChatGPT app chat**, the hook that sends the message does not run, so Codex keeps the turn
open while the run goes. Each wait lasts up to 10 minutes, and Codex waits again for a longer run.
To have it end its turn instead, say "don't wait for it", and ask it later to check the run. The
plugin recognizes an app chat by how the app starts it, which is not possible on Windows.

## Update or remove

```bash
codex plugin marketplace upgrade
codex plugin add lemma@axiomatic-ai
```

After an update, trust the hook again in `/hooks`. To remove the plugin:

```bash
codex plugin remove lemma@axiomatic-ai
```

## Settings

Ask Codex to change them, such as "set Lemma to not open the browser" or "set Lemma's environment
to staging". The settings are open browser, default model, default machine, tool output cap and
environment. Turning off open browser stops each new session opening a tab; you still get its
link. A new environment applies once you quit Codex and open it again. `LEMMA_ENV`,
`LEMMA_OPEN_BROWSER`, `LEMMA_DEFAULT_MODEL`, `LEMMA_DEFAULT_MACHINE`,
`LEMMA_MAX_TOOL_OUTPUT_CHARS` and `LEMMA_ALLOWED_DIRS` win over them when set where Codex starts.

## Which local files Lemma can reach

Files are sent from, and saved to, the folder of your Codex session and any folders in
`LEMMA_ALLOWED_DIRS`. For any other path, Codex asks you first, or the plugin refuses it. A
session started in your home folder allows nothing without asking. Hidden files and folders, such
as `.env` or `.ssh`, are always refused. The server is not held to Codex's sandbox, so it can save
a download in your session's folder even when the sandbox is read-only.

## What the plugin runs, sends and fetches

As for [Claude Code](../README.md#what-the-plugin-runs-sends-and-fetches), with these differences:

- **Runs locally:** the `lemma-mcp` server, and after each call that starts or waits on a run, a
  hook that starts a background process. That process waits for the run, even after you close
  Codex, then runs `codex queue` to tell the session, and exits.
- **Checks how it was started:** on macOS and Linux the server runs `ps` on its parent processes,
  to tell an app chat from the CLI.
- **Queued messages** reach Codex as your own messages would, so they hold only fixed wording and
  session and run ids, never text from Lemma.
- **Writes locally:** as for Claude Code, with settings, run records and a log of failed wake-ups
  in `~/.lemma-mcp/codex`, and your environment in `~/.lemma-mcp/codex.json`.

## Support

Email [developers@axiomatic-ai.com](mailto:developers@axiomatic-ai.com).
