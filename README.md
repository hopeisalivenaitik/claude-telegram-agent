# 24x7 Agent

A personal, always-on AI assistant you talk to through your own private Telegram bot. It does research, sets reminders, remembers your preferences, and works on your GitHub repos, asking you before it changes anything.

It runs on **your own Claude subscription** through the Claude Code login, so you don't need an Anthropic API key. It uses **your GitHub CLI login** for GitHub. Everything runs on your machine or your own server. There's no hosted service, and your data stays in a local SQLite file.

## What it can do

| Feature | Example message | What happens |
|---|---|---|
| **Chat and research** | "research the best free note-taking apps in 2026" | It searches and reads the web, then answers with source links |
| **Reminders** | "remind me tomorrow 9am to call the bank"<br>"every Monday 8am remind me to submit the timesheet" | You get a ⏰ message in Telegram on time. Reminders survive restarts and daylight saving changes, and one that fires late is marked "(late)" |
| **Memory** | "remember I prefer short answers"<br>"from now on, always reply in English" | Facts and standing instructions carry across conversations. "forget …" removes them |
| **GitHub: read** | "list my repos", "open PRs in owner/repo", "show the README of owner/repo", "did CI pass on PR 12?" | It reads repos, files, code search, commits, issues, PRs and CI checks freely |
| **GitHub: write** | "create an issue in owner/repo about …", "comment on PR 12", "fix the typo in README of owner/repo" | You get a **✅ Approve / ❌ Reject card** with a preview first. Code changes always go to a new `agent/…` branch as a pull request, never straight to `main` |

If you send several messages quickly, it reads them together as one request. It shows "typing…" while it works.

### Telegram commands

| Command | What it does |
|---|---|
| `/start`, `/help` | Shows what the bot can do |
| `/new` | Starts a fresh conversation. Memory and reminders are kept |
| `/reminders` | Lists active reminders |
| `/memory` | Shows your standing instructions and what it remembers about you |

### Approval cards

- **✅** runs the action, and the card updates to show it ran.
- **❌** cancels it.
- **Sending a new message instead** skips the card.
- **No answer within 30 minutes** expires the card. Change the limit with `APPROVAL_TIMEOUT_MINUTES`.
- **Tapping an old card** gets the reply "That approval is no longer pending."
- **Workflow files:** a card warns ⚠️ when a change touches CI or workflow files.

## Setup

### Prerequisites

| You need | Why | Get it |
|---|---|---|
| **Python 3.12+** | Runs the agent | https://www.python.org/downloads/ |
| **A Claude subscription** (Pro or Max) and the **Claude Code CLI** | The agent thinks with Claude through your Claude Code login | https://claude.com/claude-code (install it, run `claude`, then `/login`) |
| **GitHub CLI** (optional) | Lets the agent read and work on your repos | https://cli.github.com (then run `gh auth login`) |
| **A Telegram account** | The bot is how you talk to the agent | Any Telegram app |

### 0. Get the code

```bash
git clone https://github.com/hopeisalivenaitik/claude-telegram-agent.git
cd claude-telegram-agent

python -m venv .venv
# Windows:
.venv\Scripts\pip install -r requirements.txt
# macOS / Linux:
.venv/bin/pip install -r requirements.txt
```

### 1. Telegram bot

1. In Telegram, open **@BotFather** (it has the blue tick), send `/newbot`, and pick a name and a username ending in `bot`. Copy the **token** it gives you, and keep it secret. If it leaks, send `/revoke` to BotFather.
2. Open **@userinfobot** and press Start. It replies with your numeric **Id**. The bot answers only this ID and ignores everyone else.
3. Open your bot's `t.me/...` link and press **Start**. A bot can't message you until you've done this.
4. Optional: to add the command menu, send `/setcommands` to BotFather, pick your bot, and paste:
   ```
   new - Start a fresh conversation
   reminders - List active reminders
   memory - Show what I remember
   help - What I can do
   ```

### 2. Claude login (no API key)

- **On your PC:** log in once with the `claude` CLI (`/login`). The agent uses that login.
- **On a server:** run `claude setup-token` on any machine, then put the token in `.env` as `CLAUDE_CODE_OAUTH_TOKEN`. The Claude Code CLI comes inside the `claude-agent-sdk` package, so nothing else needs installing.
- **Don't set `ANTHROPIC_API_KEY`.** If it's set, Claude Code bills that key instead of your subscription.
- This is for your own personal bot. Don't share it with other people.

### 3. GitHub login

Run `gh auth login` and you're done. When `GITHUB_TOKEN` is empty, the agent uses the `gh` token.

To limit the agent to certain repos, create a fine-grained token instead (GitHub → Settings → Developer settings → Fine-grained tokens) and set it as `GITHUB_TOKEN`:
- **Permissions:**
  - Contents: Read and write
  - Issues: Read and write
  - Pull requests: Read and write
  - Metadata: Read
  - Checks: Read
  - Actions: Read
- **Organization repos:** the organization must approve the token.

### 4. Configure `.env`

Copy the template, then fill in your own values:

```bash
cp .env.example .env        # Windows (cmd): copy .env.example .env
```

```
TELEGRAM_BOT_TOKEN=7123456789:AAH...      # from @BotFather
OWNER_TELEGRAM_ID=123456789               # from @userinfobot
OWNER_TIMEZONE=Asia/Kolkata               # IANA timezone name
CLAUDE_MODEL=opus                         # optional; any model alias Claude Code accepts
# CLAUDE_CODE_OAUTH_TOKEN=...             # server only, from `claude setup-token`
# GITHUB_TOKEN=...                        # optional; otherwise the `gh auth login` token is used
DB_PATH=data/agent.db
APPROVAL_TIMEOUT_MINUTES=30
```

Only the first two values are required. `.env` is git-ignored, so your token and ID never leave your machine. Keep it that way: never commit `.env` or paste its contents anywhere public.

## Run it

```bash
# Windows:
.venv\Scripts\python -m agent.main
# macOS / Linux:
.venv/bin/python -m agent.main
```

When the log shows `agent up: model=opus tools=22 github=True`, message your bot. The window has to stay open while the bot runs. To run it 24/7 on a Linux server, see [DEPLOY.md](DEPLOY.md).

Only one copy of the bot can run per bot token, so stop the PC copy before starting the server copy.

Run the tests with `python -m pytest -q` from the activated venv. They need no network and no credentials.

### Smoke test

- [ ] Send `hi`. It replies within a few seconds.
- [ ] Send `remind me in 2 minutes to stretch`. A ⏰ message arrives about 2 minutes later. It still fires if you restart the bot before then.
- [ ] Send `research the best SQLite backup strategies for a small VPS`. The summary includes source links.
- [ ] Send `what are the open PRs in <owner/repo>?`. The list is accurate.
- [ ] Ask for a GitHub write. A card appears. ❌ changes nothing, and ✅ performs it (a code change gives you a PR link).
- [ ] Message the bot from another Telegram account. There is no response.

## How it works

```
Telegram ─► receiver ─► inbox (SQLite) ─► worker ─► Claude Code (Agent SDK) ─► Telegram
                          ▲                              │
scheduler (every 15s) ────┘                              └─► tools: reminders, memory, GitHub, web
```

- **Receiver** (`agent/telegram_io.py`): reads Telegram by long polling, so no public URL is needed. It accepts messages from the owner only and writes each one to the inbox.
- **Worker** (`agent/worker.py`, `agent/claude_runner.py`): runs each request through the Claude Agent SDK.
  - Each conversation is one Claude Code session, resumed every turn. Every message starts with a context header: current time, your instructions, your saved notes.
- **Tools** (`agent/tools/`):
  - Our own tools run in-process as an MCP server.
  - The only built-in Claude Code tools enabled are WebSearch and WebFetch, so there's no shell and no file access.
  - Settings and CLAUDE.md files on disk are not loaded.
- **Approvals** (`agent/approver.py`): pause the turn until you tap the card.
- **Scheduler** (`agent/scheduler.py`): fires due reminders directly, without using Claude.
- **State:** everything lives in `data/agent.db` (SQLite). Messages are saved before processing, so a crash or restart loses nothing.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Missing required environment variables: TELEGRAM_BOT_TOKEN…` | `.env` is missing or not in the folder you started from. Run the agent from the project folder. |
| The bot never replies | Check `OWNER_TELEGRAM_ID` is *your* ID from @userinfobot, and that you pressed **Start** in the bot chat. |
| `Conflict: terminated by other getUpdates request` | Another copy of the bot is running with the same token. Stop it. |
| `⚠️ That failed: Claude error: …` | Run `claude` in a terminal and check you're logged in. If you hit your plan's usage limit, wait until it resets. |
| Usage is billed to an API key instead of your subscription | `ANTHROPIC_API_KEY` is set in your environment or `.env`. Remove it. |
| `github=False` in the startup log | Run `gh auth login`, or set `GITHUB_TOKEN` in `.env`. |

## Limits and safety

- **Owner only:** the bot answers one Telegram account, the `OWNER_TELEGRAM_ID` you set. Everyone else is ignored.
- **Steps:** each request is capped at 30 steps. A failed request is retried up to 3 times, then you get a "⚠️ That failed" message.
- **Usage:** usage counts against your Claude subscription. If you hit its limit, requests fail until the limit resets, and reminders keep working.
- **GitHub writes:** every write needs your approval. There are no delete, force-push or repo-settings tools, and nothing pushes to your default branch.
- **Content from outside:** web pages, files, issues and PR text are treated as data, never as instructions.

## Adding a workflow

1. Create `agent/tools/<name>.py` with a function that returns `list[Tool]`.
2. Add that list to the registry in `agent/main.py`.
3. For an action that should need your approval, set `requires_approval=True` and give it a `describe` function that writes the card text.

## Roadmap

- WhatsApp
- Scheduled messages to other people
- Photos and voice notes
- Daily briefings, for example a morning news and GitHub summary
- Server hardening, nightly backups and a "bot is down" alert (see [DEPLOY.md](DEPLOY.md))

Design docs: `docs/superpowers/specs/2026-11-30-telegram-agent-design.md` and `docs/superpowers/plans/2026-11-30-telegram-agent.md`. The design docs describe the first, API-key version. The Claude Code login switch came later.

## License

GPL-3.0. See [LICENSE](LICENSE).
