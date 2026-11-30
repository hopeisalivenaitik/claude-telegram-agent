# Deploying to a Linux VPS (Ubuntu 22.04+/Debian 12)

```bash
# as root
apt update && apt install -y python3 python3-venv git
useradd --system --create-home --home-dir /opt/24x7-agent agent
sudo -u agent git clone <your-repo-url> /opt/24x7-agent/app   # or copy the folder with scp
cd /opt/24x7-agent/app
sudo -u agent python3 -m venv .venv
sudo -u agent .venv/bin/pip install -r requirements.txt
sudo -u agent cp .env.example .env && sudo -u agent nano .env   # fill in secrets
chmod 600 .env
sudo -u agent .venv/bin/python -m pytest -q                      # should be all green

cp deploy/agent.service /etc/systemd/system/agent.service
systemctl daemon-reload
systemctl enable --now agent
journalctl -u agent -f        # watch logs; expect "agent up: model=claude-opus-5-5 ..."
```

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
