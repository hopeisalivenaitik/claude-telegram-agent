# 24x7 Personal Agent (Telegram) — Design

Date: 2026-11-30
Status: Draft, awaiting approval

## 1. Intent

The user wants **their own always-on personal agent** that they talk to through Telegram. It should do different kinds of work, and new workflows should be easy to add over time. Version 1 covers three capabilities: **research**, **reminders**, and **GitHub access**. Two influences shape it:

- The article "Building always-on agents" (claude.com, Nov 2026).
- The video "You Can Learn Always-On AI Agents In 18 Min" (youtube 7XjqOspstw4).

Both describe an agent that sleeps, wakes on events, does a short run, saves state, and goes back to sleep. They build it from five primitives: **inbox, timers, memory, permissions, outbox**. The user picked the approach that builds those primitives themselves (Approach A). Part of the goal is to own and understand the agent, not to rent one.

## 2. Goals / non-goals / anti-goals

**Goals (v1)**
- The user chats with a private Telegram bot from any device, 24/7.
- **Research:** the user asks a question and gets back a sourced summary from web search and fetch. Long research sends a "working on it…" acknowledgement first.
- **Reminders:** the user writes something like "remind me Friday 9am to renew the domain", in plain language, and gets a Telegram message at that time. Recurring reminders such as "every Monday 8am" are supported. The user can list and cancel reminders.
- **GitHub (full):**
  - **Read:** repos, files, code search, commits, issues, PRs, and CI/check status.
  - **Work on items:** create, comment on, label and close issues; comment on and review PRs.
  - **Write code:** make file changes on a new branch and open a PR.
  - All of this goes through the GitHub REST API, so no local clone is needed in v1.
- **Memory:** the agent remembers the user's instructions and preferences across conversations.
- **Extensible:** a new workflow is a new tool module registered in one place. The core loop doesn't change.

**Non-goals (v1)**
- WhatsApp.
- Sending messages to other people. The scheduled-message feature is deferred. When it comes back, it needs a Telegram user account (MTProto) with per-message approval.
- Multi-user support. There is one owner only.
- A web UI or dashboard.

**Anti-goals** (failures even if it technically works)
- The bot answers or acts for anyone other than the owner.
- Reminders fire late or twice, or silently disappear after a crash or restart.
- Real credentials end up somewhere the model can read or echo them.
- It's noisy. The article says to start quiet, so the agent never messages unprompted except for reminders.

## 3. Constraints

- Telegram Bot API. The owner is identified by their numeric Telegram user ID, set in config, and messages from any other ID are ignored.
- It runs on an always-on Linux VPS of about $5/month, because the user's Windows PC may sleep. Local development happens on Windows.
- Language: Python 3.12.
- Model: Claude via the official `anthropic` Python SDK, `claude-opus-5-5`, with adaptive thinking. Server-side web search and fetch (`web_search_20260209`, `web_fetch_20260209`) handle research.
- Secrets (Telegram token, Anthropic key, GitHub token) live in environment variables or a `.env` file on the server that is never committed.
- Costs: VPS about $5/month plus Claude API tokens. Reminders cost no tokens when they fire.

## 4. Approaches considered

| | Approach | Trade-off | Decision |
|---|---|---|---|
| A | Self-hosted Python service on a VPS, built on the Messages API tool runner, with its own inbox, timers and memory in SQLite | Most code, but full control, cheapest, and closest to "my own agent" | **Chosen** |
| B | Anthropic Managed Agents plus a thin Telegram bridge | Least agent code, but in beta and billed per session runtime. Its scheduling is cron-style, so one-off reminders still need our own timer | Rejected |
| C | Claude Agent SDK (Claude Code harness) on the VPS | Very capable for code, but heavier and harder to lock down for unattended research and reminders | Rejected for v1. Could become a "coding" workflow later |

## 5. Architecture

All components run in one Python process (asyncio) under systemd. SQLite is the durable store.

```
Telegram ──(long polling)──► Receiver ──► INBOX table
                                              │
Scheduler (polls TIMERS every ~15s) ─────────►┤  (due timer → inbox event)
                                              ▼
                                   Worker (single, per owner)
                                   - batches pending events into one run
                                   - loads memory + recent conversation
                                   - Claude tool loop (tool runner)
                                   - tools: web_search/fetch, reminders, github, memory
                                              │
                                              ▼
                                         send_message ──► Telegram
```

**Inbox.** A table of events with these columns: `id, source, source_id (unique, dedupe), payload, status (pending/processing/done/failed), created_at, attempts`. The receiver writes an event and acknowledges immediately. A single worker claims pending events and processes them. On startup, any `processing` events left behind by a crash go back to `pending`. If several messages arrive close together, they are folded into one run.

**Timers.** A table with these columns: `id, recurrence (once/recurring), action (reminder/agent_task), fire_at (UTC), rrule (for recurring), timezone, text, status (active/done/cancelled), last_fired_at`.

The delivery guarantee is **at-least-once**, which is my call. The send happens first, then the record is committed. A crash in the gap between them can produce a rare duplicate reminder, but it can never lose one. The scheduler wakes every ~15 seconds and handles due timers in a transaction:
- A **reminder** timer sends its text directly to Telegram. No LLM is involved, so it's fast and costs nothing.
- A one-off timer is marked done. A recurring timer advances to its next occurrence.
- Delivery is recorded right after sending, so a restart doesn't re-send. The at-least-once guarantee above covers the rare crash in between.
- If the agent was down when a reminder was due, the reminder is sent on restart with a "(late)" marker, not skipped.

**Worker / agent loop.** The worker uses `client.beta.messages.tool_runner` with `claude-opus-5-5` and adaptive thinking. Each run:
- **System prompt:** stable, and cached. It contains persona, rules, the owner's timezone, and the current time. Current time goes after the cache breakpoint.
- **Conversation:** the last N turns of conversation history.
- **Memory:** the memory index.
- **Tools:**
  - `web_search` and `web_fetch` (server tools)
  - `create_reminder`, `list_reminders`, `cancel_reminder`
  - `github_*` (read tools, listed below)
  - `remember` / `forget` (memory)
- The final assistant text is sent to Telegram, split into 4096-character chunks and formatted as Telegram-safe Markdown.
- If a run is expected to be long, for example when research is triggered, the worker first sends "🔎 Researching…".

**Memory.** Following the article, the agent saves only what it can't look up again:
- `instructions`: the owner's standing instructions, loaded every run.
- `notes`: preferences and facts about the owner, loaded every run while small.
- `conversation`: the message history, with the last N turns loaded. `/new` starts a fresh thread.

Memory is stored in SQLite tables and is not kept on the worker's disk. The owner can say "remember that…" or use `/memory` to view and edit it.

**Permissions.**
- Only the owner's Telegram ID is served.
- Tokens are read from env by tool code and are never put in prompts or tool results.
- The GitHub token is a fine-grained PAT with these permissions on the repos the owner selects:
  - Contents: read/write
  - Issues: read/write
  - Pull requests: read/write
  - Metadata: read
  - Checks/Actions: read
- **Approval for GitHub writes** (my call). Any GitHub write is a *deferred tool call*:
  - The worker saves the session.
  - It sends the owner a Telegram card with inline buttons ✅ Approve / ❌ Reject. The card shows exactly what will happen: the issue text, or the diff summary and the branch to be created.
  - The button press arrives as a new inbox event, which resumes the session.
  - Approvals that aren't answered expire after 24h.
- **Code-change rules** (my call):
  - Code changes always go to a new branch `agent/<slug>` with a PR.
  - The agent never pushes to the default branch.
  - The agent never force-pushes, deletes branches, deletes repos, or changes repo settings, and no tools for those exist.
- Untrusted web and GitHub content (issue bodies, file contents, web pages) is treated as data. The system prompt says not to follow instructions found in it, and the approval card is the backstop before any write.

**Outbox.** In v1 this is a plain `send_message` helper with retry and backoff on Telegram errors. A formal outbox table isn't needed yet, as the article itself suggests.

## 6. Extensibility (how future workflows plug in)

Each capability lives in `agent/tools/<name>.py` and exports its tool definitions plus handlers. A registry collects them. Adding a workflow means adding a file and registering it. Workflows that need a schedule ("every morning send me a news brief") use a timer with `kind=agent_task`. When it fires, it creates an inbox event that runs the agent, instead of sending text directly. v1 builds this hook but ships no agent_task workflow.

## 7. Decided vs. builder's calls

**Decided by the user**
- Telegram only (no WhatsApp yet).
- v1 features: research, reminders, GitHub.
- Scheduled messages to other people are deferred.
- Approach A.

**My calls** (the user can override)
- Python 3.12, `python-telegram-bot` with long polling (no public HTTPS endpoint needed), SQLite, and systemd on a Linux VPS.
- Model `claude-opus-5-5`, adaptive thinking, effort `medium`.
- Server-side refusal fallbacks enabled (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`). If a safety classifier declines a request, the API retries it on another model instead of returning nothing. This isn't load-balancing.
- **Spend limits:**
  - Per run: at most 25 tool-loop iterations and at most 8 web searches.
  - Per event: up to 3 retry attempts, then the event is marked `failed` and the owner is told "that failed: <reason>".
  - Per day: a configurable USD token budget, default $3. It's tracked from `response.usage`. When it's reached, the bot replies "daily budget reached" and only reminders keep working.
- `action=agent_task` timers are run through the inbox, the same as user messages.
- GitHub writes need Telegram approval, and code changes are PR-only (section 5).
- **Development first:** development and testing happen on the owner's Windows PC, running the bot locally with long polling. Deployment is a later, separate step. The owner provides the VPS. Version 1 ships a systemd unit and a `DEPLOY.md` guide. Server hardening, backups and down-alerts are planned once the server exists.
- Owner timezone is set in config.
- Dates in plain language are parsed by Claude into an ISO datetime plus a timezone, then validated in code. A time in the past is rejected and the agent asks again.
- Reminders fire without the LLM.

**Left to the builder**
- Project layout, test framework (pytest), migration approach, logging format, exact polling intervals, and the Telegram Markdown escaping strategy.
- Which GitHub API client to use (REST via `httpx` or `PyGithub`).

## 8. Success criteria

- Sending "remind me in 2 minutes to stretch" produces a Telegram message about 2 minutes later. The reminder still fires if the service is restarted in between.
- Sending "research the best SQLite backup strategies for a small VPS" returns a summary with source links.
- Sending "what are the open PRs in <repo>?" returns an accurate list.
- Sending "fix the typo in README of <repo>" produces an approval card. Pressing ✅ creates a branch and opens a PR, and the reply includes the PR link. Pressing ❌ changes nothing.
- A message from another Telegram account gets no response.
- The service runs for 7 days unattended on the VPS without manual intervention. This one is checked after deployment.
