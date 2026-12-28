<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/tinybox-wordmark-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="./assets/tinybox-wordmark-light.svg" />
    <img alt="TinyBox Framework" src="./assets/tinybox-wordmark-dark.svg" height="52" />
  </picture>
</p>

<h3 align="center">TinyBox Framework</h3>

<p align="center">
  <strong>Official open-source community node framework for <a href="https://tinybox.aayushsrivastava.com">tinybox.aayushsrivastava.com</a>.</strong><br />
  Donate unused laptops, spare PCs, Raspberry Pis, or idle VPS hardware to help power free micro-container hosting for developers.
</p>

<p align="center">
  <a href="https://tinybox.aayushsrivastava.com"><img src="https://img.shields.io/badge/platform-tinybox.aayushsrivastava.com-00E599?style=flat-square&labelColor=0C0D0D" alt="TinyBox Platform" /></a>
  <img src="https://img.shields.io/badge/license-MIT-00E599?style=flat-square&labelColor=0C0D0D" alt="MIT License" />
  <img src="https://img.shields.io/badge/python-3.11%2B-00E599?style=flat-square&labelColor=0C0D0D" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/sandbox-CapDrop_ALL-FBBF24?style=flat-square&labelColor=0C0D0D" alt="Hardened Sandbox" />
</p>

<p align="center">
  <img src="./assets/og-image.png" alt="TinyBox Framework" width="760" />
</p>

---

## Why Donate Unused Hardware to TinyBox? (Host Safety First)

**[TinyBox](https://tinybox.aayushsrivastava.com)** gives students and hobby developers free, isolated Docker containers for Discord bots, Telegram bots, and scheduled scripts. **TinyBox Framework** lets anyone safely contribute idle hardware to the TinyBox network without risking their home network or host OS:

- **Zero Home Port Forwarding:** The daemon binds strictly to `127.0.0.1:8000` and connects outbound through **Cloudflare Tunnel**. You never open ports on your home router or expose your home IP.
- **Home IP Spam Protection:** `scripts/harden-firewall.sh` drops all outbound SMTP traffic (TCP port `25`) from containers via `DOCKER-USER` iptables so your ISP IP reputation stays clean.
- **Hardened Container Sandbox:** Every guest container runs unprivileged with `CapDrop: ALL`, `no-new-privileges:true`, strict memory (`128m`/`256m`/`512m`), `0.5 vCPU`, `100 PIDs`, and `restart_policy="no"`.
- **You Control Your Capacity:** Set `TINYBOX_MAX_CONTAINERS` in `.env` (auto-suggested by `install.sh` from your host RAM). Once your cap is reached, the node rejects new containers with `503` so your hardware stays cool and responsive.
- **Automatic Expiry Cleanup:** Per-container OS `crontab` jobs (`# tinybox-expire:<id>`) automatically pause containers when their 6-hour timer expires.
- **Easy Opt-Out Anytime:** Run `sudo systemctl disable --now tinybox-framework cloudflared` to disconnect your machine cleanly at any time.

---

## Donate a Node to `tinybox.aayushsrivastava.com`

### 1. Run the One-Command Installer
On any **Debian 12** or **Ubuntu 22.04+** machine (minimum recommended: 2 vCPU, 2 GB RAM, 20 GB free disk):

```bash
git clone https://github.com/<your-username>/tinybox-framework.git ~/tinybox-framework
cd ~/tinybox-framework
bash install.sh
```

`install.sh` automatically:
1. Installs Docker Engine, Python `venv`, `cron`, and `iptables-persistent`.
2. Pre-pulls `node:20-alpine`, `python:3.12-alpine`, and `alpine:latest`.
3. Detects your CPU/RAM/disk, asks for your `TINYBOX_MAX_CONTAINERS` limit, and generates a 64-character `WORKER_API_KEY` into `chmod 600 .env`.
4. Blocks outbound port `25` in `DOCKER-USER` iptables.
5. Optionally enables ZRAM compressed swap and disables laptop lid-close sleep.
6. Starts `tinybox-framework.service` on `127.0.0.1:8000` and optionally connects Cloudflare Tunnel.

### 2. Submit Your Node for Approval
Open a **[Donate a Node](./.github/ISSUE_TEMPLATE/donate_node.md)** issue in this repository with the hardware summary printed by `install.sh` (CPU, RAM, free disk, region, and `TINYBOX_MAX_CONTAINERS`).

> **Security Warning:** Never paste your `WORKER_API_KEY` or Cloudflare Tunnel token in a public GitHub issue. Once your node is approved, the TinyBox maintainers will reach out privately to link your tunnel and API key to `https://tinybox.aayushsrivastava.com`.

---

## Configuration (`.env`)

Copy `.env.example` to `.env` (`chmod 600 .env`):

| Variable | Default | Description |
| :--- | :--- | :--- |
| `WORKER_API_KEY` | *(required)* | Shared secret required in `X-API-Key` header |
| `TINYBOX_NODE_NAME` | `tinybox-node` | Friendly node identifier (`node1`, `community-eu-1`, etc.) |
| `TINYBOX_CONTROL_PLANE_URL` | `https://tinybox.aayushsrivastava.com` | TinyBox control plane URL |
| `TINYBOX_MAX_CONTAINERS` | `0` (set by `install.sh`) | Hard cap on containers allowed on this node (`0` = unlimited) |
| `TINYBOX_HOST` | `127.0.0.1` | Bind address (keep `127.0.0.1` behind Cloudflare Tunnel) |
| `TINYBOX_PORT` | `8000` | Listen port |
| `TINYBOX_DATA_DIR` | `./data` | Directory for `/app` volumes, `expirations.json`, and `cron.log` |
| `TINYBOX_MAX_VOLUME_MB` | `512` | Max persistent disk usage per container volume |

---

## API Contract

All endpoints except `GET /health` require `X-API-Key: <WORKER_API_KEY>`.

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/health` | Unauthenticated health and capacity check (`status`, `node`, `max_containers`) |
| `GET` | `/containers` | List all managed containers with live statuses and `expires_at` |
| `POST` | `/containers/create` | Create and start an isolated container (enforces `TINYBOX_MAX_CONTAINERS`) |
| `POST` | `/containers/{id}/start` | Start container and sync expiry cron |
| `POST` | `/containers/{id}/stop` | Stop container gracefully and clear expiry cron |
| `POST` | `/containers/{id}/restart` | Restart container |
| `POST` | `/containers/{id}/expiry` | Update `expires_at` and reschedule OS `crontab` job |
| `DELETE` | `/containers/{id}` | Remove container, volume, and expiry cron |
| `GET` | `/containers/{id}/logs?tail=100` | Fetch container stdout/stderr logs (max `tail=500`) |
| `GET` | `/containers/{id}/stats` | Live CPU %, RAM, PIDs, network, and `/app` disk usage |
| `WS` | `/containers/{id}/terminal?token=...` | Interactive PTY WebSocket shell |
| `GET/PUT/DELETE` | `/containers/{id}/files` | Jailed `/app` file manager |
| `POST` | `/containers/{id}/deploy` | Sandboxed Git clone + `tinybox.json` build and restart |

---

## Standalone Helper Scripts

- `sudo bash scripts/harden-firewall.sh`: Block outbound port 25 in `DOCKER-USER`
- `sudo bash scripts/setup-zram.sh`: Enable 50% LZ4 ZRAM swap
- `sudo bash scripts/disable-lid-sleep.sh`: Keep headless laptops awake with lid shut
- `bash scripts/setup-cloudflared.sh`: Connect node via Cloudflare Tunnel

## Contributing & Security

- Read [CONTRIBUTING.md](./CONTRIBUTING.md) before opening a pull request.
- Report security issues privately via [SECURITY.md](./SECURITY.md).
- See [CHANGELOG.md](./CHANGELOG.md) for release history.

## License

MIT License. See [LICENSE](./LICENSE).
