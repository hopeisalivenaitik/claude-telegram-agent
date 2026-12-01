# Deploying to a Linux VPS (Ubuntu 22.04+/Debian 12)

```bash
# as root
apt update && apt install -y python3 python3-venv git
useradd --system --create-home --home-dir /opt/24x7-agent agent
sudo -u agent git clone https://github.com/hopeisalivenaitik/claude-telegram-agent.git /opt/24x7-agent/app   # or copy the folder with scp
cd /opt/24x7-agent/app
sudo -u agent python3 -m venv .venv
sudo -u agent .venv/bin/pip install -r requirements.txt
sudo -u agent cp .env.example .env && sudo -u agent nano .env   # fill in secrets (see below)
chmod 600 .env
sudo -u agent .venv/bin/python -m pytest -q                      # should be all green

cp deploy/agent.service /etc/systemd/system/agent.service
systemctl daemon-reload
systemctl enable --now agent
journalctl -u agent -f        # watch logs; expect "agent up: model=opus ... github=True"
```

Logins on the server:

- **Claude:** run `claude setup-token` (on your PC is fine) and set `CLAUDE_CODE_OAUTH_TOKEN=` in `.env`. The Claude Code CLI ships inside the `claude-agent-sdk` package, so nothing else needs installing. Don't set `ANTHROPIC_API_KEY`.
- **GitHub:** either set `GITHUB_TOKEN` in `.env`, or install the GitHub CLI and run `sudo -u agent gh auth login`.

Only one instance may run per bot token. Stop the local copy on your PC before starting the server copy.

## Updating

```bash
cd /opt/24x7-agent/app && sudo -u agent git pull && sudo -u agent .venv/bin/pip install -r requirements.txt
systemctl restart agent
```

## To do once the server exists (next planning round)

- [ ] **Hardening:** SSH keys only, `ufw` allowing SSH only (no inbound ports are needed), and unattended upgrades.
- [ ] **Backups:** a nightly `sqlite3 data/agent.db ".backup ..."` copied off the box.
- [ ] **Down alert:** an external heartbeat, for example a healthchecks.io ping from the scheduler, so you hear about it when the bot is down.
