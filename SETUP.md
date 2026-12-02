# Setting up dbox — instructions for an AI assistant

You are an AI coding assistant (Claude Code, Codex, or similar) and your human asked you to install
dbox for them. Follow these steps in order. Every step has a check; do not move on until it passes.
Talk to the human in their language. Ask them only the questions marked **ASK**; decide everything
else yourself.

## 1. Prerequisites

```sh
python3 --version          # needs 3.11+
pipx --version || python3 -m pip install --user pipx && python3 -m pipx ensurepath
which claude codex         # at least one must exist: this is the agent dbox will drive
```

If neither `claude` (Claude Code) nor `codex` (Codex CLI) is on PATH, stop and tell the human dbox
needs one of them installed and signed in. You are probably running inside one already — use the
same one.

## 2. Install

```sh
git clone https://github.com/buallen/dbox.git ~/dbox
pipx install --editable ~/dbox
dbox --help                # check: prints the command list
```

## 3. Configure — non-interactive

**ASK** (all optional; skip what they don't use):
- Which language for the UI — Chinese or English?
- Their GitHub username, if they review PRs.
- Their Jira base URL, if they use Jira.

Then run, filling in only what you got:

```sh
dbox init --json [--lang en] [--github-user NAME] [--jira-url https://example.atlassian.net]
```

`dbox init` detects the local agent (Claude Code preferred, else Codex), writes
`~/.config/dbox/config.toml`, creates the data directory, and prints one JSON line. Check:
`"ok": true`. If `"ok": false`, read `checks[].hint` for each failed required check, fix it, and
rerun with `--force`.

The agent runs unattended: Claude with `--permission-mode bypassPermissions`, Codex with
`--dangerously-bypass-approvals-and-sandbox` (`--yolo`). Mention this to the human in one sentence.

Codex runs with `--ignore-user-config` (personal hooks and MCP servers can wait for a human and hang
an unattended run). If their `~/.codex/config.toml` sets a custom `model_provider` (a company
gateway), copy that provider into `[codex] args` as `-c` overrides — see `docs/config.md` — then
verify with a real call: `dbox add "test" --next "count the lines of /etc/hosts"` and `dbox run <id>`.

## 4. Connect message sources

- **Lark / Feishu** (chats, threads, tasks): needs `lark-cli` installed. The human must sign in
  once, in their own browser — run `lark-cli auth login` and let them complete it. Never ask for
  their password.
- **GitHub PRs**: `gh auth status` must show them logged in (`gh auth login` otherwise; the human
  completes it).
- **Jira**: credentials come from a command, never a plaintext value. Put the commands that print
  the user and token into the config, e.g. on macOS store them in Keychain and use
  `security find-generic-password -s jira-token -w`.
- **Email**: see `docs/config.md`.

Skip anything the human doesn't use — dbox works with any subset.

## 5. Keep it fresh

Schedule `dbox refresh` hourly so replies come back on their own:
macOS → `docs/launchd.md`, Linux → `docs/systemd.md`. Use the real path from `which dbox`.

## 6. Optional: their own DBox bot on Lark

**ASK**: do they want to decide from Lark (cards on the phone)? If yes, each person creates their
**own** bot — nothing is shared. The clicks in the developer console must be done by the human;
you guide them one step at a time and do everything else:

1. Have them open the Lark developer console (open.larksuite.com/app, or open.feishu.cn for Feishu),
   create a custom app named **DBox**, add the **Bot** capability, add the scopes `im:message`,
   `im:message:send_as_bot`, `contact:user.id:readonly`, subscribe to `im.message.receive_v1`
   over the long connection (WebSocket), then create and publish a version. Full checklist:
   `docs/lark.md` section 1.
2. **ASK** for the App ID and App Secret. Store the secret in the OS keychain right away
   (macOS: `security add-generic-password -s dbox-lark-secret -a "$USER" -w '<secret>'`) and never
   write it to a file.
3. Save the app and look up their open_id under this bot:
   ```sh
   dbox init --force --json --lark-app-id <APP_ID> \
     --lark-secret-cmd "security find-generic-password -s dbox-lark-secret -w" [--lang …] [--github-user …]
   dbox lark whoami --email <their work email> --save
   dbox lark push --dry-run      # check: lists what would be sent, no error
   ```
   (`--force` rewrites the config, so repeat the options from step 3.)
4. Run `dbox lark serve` under launchd/systemd (`docs/launchd.md`, `docs/systemd.md`) so replies on
   the cards are handled.

## 7. Verify and hand over

```sh
dbox doctor                                    # check: exit code 0
dbox add "Try dbox" --next "press Enter on this item"
dbox list                                      # check: the item is listed
```

Then tell the human: "Type `dbox` in a terminal. `?` shows every key." Do not turn on hosted mode
(`b`) for them — that is their call.

## Rules

- Never write a secret in plaintext into a file; only commands that print secrets.
- Never send a message, create a ticket, or post anything on the human's behalf during setup.
- If a step fails twice, stop and tell the human exactly what failed and what you tried.
