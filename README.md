# 24x7 Agent

Your personal always-on agent, reached through a private Telegram bot. Version 1 covers:

- **Research.** It searches and reads the web, and answers with source links.
- **Reminders.** One-off ("remind me Friday 9am…") or recurring ("every Monday 8am…").
- **Memory.** It remembers your preferences across conversations.
- **GitHub.** It reads repos, files, issues, PRs and CI. It can also create or update issues, comment, review, and propose code changes as PRs. **Every GitHub write needs you to tap ✅ in Telegram first.**

Design: `docs/superpowers/specs/2026-11-30-telegram-agent-design.md`. Plan: `docs/superpowers/plans/2026-11-30-telegram-agent.md`.

## How it works

```
Telegram ─► receiver ─► inbox (SQLite) ─► worker ─► Claude Code (Agent SDK) ─► Telegram
                        ▲
scheduler (every 15s) ──┘   (reminders are sent directly, no tokens spent)
```

The process runs three parts:

- **Receiver.** It reads updates from Telegram by long polling and writes each one to the inbox. No public URL is needed.
- **Worker.** It takes events from the inbox one batch at a time and runs the turn through Claude Code via the Claude Agent SDK, using your Claude login (no API key). Each conversation is one Claude Code session, resumed every turn. Our tools (reminders, memory, GitHub) run in-process; the only built-in tools enabled are WebSearch and WebFetch.
- **Scheduler.** It fires due reminders.

When Claude wants a GitHub write, the turn pauses and you get a ✅/❌ card. A tap approves or rejects it; sending a new message instead skips it; no answer within `APPROVAL_TIMEOUT_MINUTES` (default 30) expires it.

All state lives in `data/agent.db`. A restart resumes where the agent left off.

## One-time setup

1. **Create the bot.** In Telegram, open **@BotFather**, send `/newbot`, and follow the prompts. Copy the token.
2. **Find your Telegram user ID.** Message **@userinfobot**, and it replies with your numeric ID. The bot ignores everyone except this ID.
3. **Claude login.** On your PC, log in once with `claude` (`/login`); the agent uses that login. On a server, run `claude setup-token` and put the token in `.env` as `CLAUDE_CODE_OAUTH_TOKEN`. Don't set `ANTHROPIC_API_KEY`, or Claude Code bills that key instead of your subscription. Use this for your own bot only; don't share it with other people.
4. **GitHub.** Run `gh auth login` and you're done: the agent uses the `gh` token when `GITHUB_TOKEN` isn't set. To limit it to certain repos instead, create a fine-grained token (GitHub → Settings → Developer settings → Fine-grained tokens) and set `GITHUB_TOKEN`.
   - **Repository access:** choose the repos the agent may touch.
   - **Permissions:**
     - Contents: Read and write
     - Issues: Read and write
     - Pull requests: Read and write
     - Metadata: Read
     - Checks: Read
     - Actions: Read
   - **Organization repos:** the organization must approve the token.
5. Copy `.env.example` to `.env` and fill it in. `OWNER_TIMEZONE` takes a name such as `Asia/Kolkata`.

## Run locally (Windows / macOS / Linux)

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt     # macOS/Linux: .venv/bin/pip
.venv/Scripts/python -m agent.main
```

Run the tests with `.venv/Scripts/python -m pytest -q`.

## Commands

- `/start`: help
- `/new`: start a fresh conversation. Memory is kept.
- `/reminders`: list active reminders
- `/memory`: show what the bot remembers about you

## Smoke test (do these once it's running)

- [ ] Send "remind me in 2 minutes to stretch". A ⏰ message arrives about 2 minutes later. Restart the process before the reminder is due, and it still fires.
- [ ] Send "research the best SQLite backup strategies for a small VPS". You get a summary with source links.
- [ ] Send "what are the open PRs in <owner/repo>?". You get an accurate list.
- [ ] Send "fix the typo in README of <owner/repo>". An approval card appears. ✅ opens a PR and the reply includes the link. ❌ changes nothing.
- [ ] Message the bot from a different Telegram account. There is no response.

## Limits and safety

- Each request is capped at 30 steps.
- A failed request is retried up to 3 times, then the bot tells you it failed.
- Usage counts against your Claude subscription's limits. If you hit them, requests fail with a ⚠️ message until the limit resets; reminders keep working.
- The agent never pushes to your default branch. Code changes always go to `agent/<slug>` with a PR. There are no delete, force-push or settings tools.
- Content from the web and GitHub is treated as data, never as instructions.

## Adding a workflow

Create `agent/tools/<name>.py`. It exports a function that returns `list[Tool]`. Add that list to the registry in `agent/main.py`. For a gated action, set `requires_approval=True` and give it a `describe`.
