# End-to-end checks

These check that the plugin still installs and is wired together. They don't judge Claude's or
Lemma's answers.

```bash
cd plugins/lemma/server
uv run pytest e2e
```

- `test_install.py`: Claude Code adds this checkout as a marketplace, installs the plugin into a
  new project, lists its skill and MCP server, and connects to the server. Both manifests pass
  `claude plugin validate`. Needs the `claude` CLI; no sign-in.
- `test_wiring.py`: the server started as `.mcp.json` starts it lists the expected tools, and the
  wake hook's matcher catches exactly the tools that start or wait on a run. The hook command
  is fed the event Claude Code sends after `create_conversation` and wakes Claude; it runs with
  a keyring that holds no Lemma token, so it never signs in.
- `test_catch_up.py`: a real Claude Code starts a run, is closed or killed while it goes on, and is
  opened again in the same project. The user sees the result at once, and not again at the start
  after that. `stand_ins.py` plays both Lemma and Claude's model on this machine, so it needs the
  `claude` CLI but no account, costs nothing and sends nothing to Lemma. Claude Code gets its own
  home folder, so your settings and sign-ins are left alone. Needs `openssl`.

All run the plugin from a copy of this checkout without its `.venv`, so the server and hook
build the same environment a user gets, without the dev packages.

CI runs them on every pull request (`.github/workflows/tests.yml`).

## Before a release, check by hand

In Claude Code, with the plugin installed from the branch:

1. Sign out of Lemma (`logout` tool), then start a conversation. The browser sign-in opens, and
   the tool goes on once you have signed in.
2. Start a short run and let Claude go idle. When the run ends, Claude wakes on its own and
   reports it.
