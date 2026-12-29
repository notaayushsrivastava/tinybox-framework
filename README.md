<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./assets/tinybox-wordmark-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="./assets/tinybox-wordmark-light.svg" />
  <img alt="TinyBox Framework" src="./assets/tinybox-wordmark-dark.svg" width="260" />
</picture>

<h3>Open-Source Community & Dedicated Compute Node Runtime for <a href="https://tinybox.aayushsrivastava.com">TinyBox</a></h3>

<p>
  Turn any spare <strong>Windows 10/11 PC</strong>, <strong>Debian/Ubuntu server</strong>, or <strong>NVIDIA GPU rig</strong> into an isolated, zero-port-forwarding compute node for <a href="https://tinybox.aayushsrivastava.com">tinybox.aayushsrivastava.com</a>.
</p>

<p>
  <a href="https://tinybox.aayushsrivastava.com"><img src="https://img.shields.io/badge/Platform-tinybox.aayushsrivastava.com-00E599?style=flat-square&logoColor=0c0d0d" alt="TinyBox Platform" /></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-181a1c?style=flat-square" alt="MIT License" /></a>
  <img src="https://img.shields.io/badge/OS-Windows%2010%2F11%20%7C%20Debian%20%7C%20Docker-181a1c?style=flat-square" alt="Supported OS" />
  <img src="https://img.shields.io/badge/Python-3.10%2B-181a1c?style=flat-square" alt="Python 3.10+" />
</p>

<br />

<img src="./assets/og-image.png" alt="TinyBox Compute Platform Banner" width="760" />

</div>

---

## Why TinyBox Framework?

- **Runs Silently on Normal Windows PCs:** No dedicated Linux machine needed. `install.ps1` sets up a silent Windows System Tray app with one-click **Pause Donations (Gaming Mode)**, **Force Stop All**, and automatic CPU/RAM throttling so your PC stays responsive.
- **Strict Domain & Control-Plane Locking:** Every node enforces exact `Host` header validation (`node<id>-tinybox.aayushsrivastava.com` or `com<id>-tinybox.aayushsrivastava.com`) and connects exclusively outbound through a Cloudflare Tunnel with **zero home router port forwarding**.
- **Rollback-Safe Auto-Updating:** Nodes check for updates every 6 hours, defer while ephemeral tasks or GPU runs are active, validate changes with `pip` and `py_compile`, and automatically roll back via `git reset --hard` if anything fails.
- **Full Workload Support:** Hosts 6-hour micro-containers (with live IDE & WebSocket terminal), disposable one-shot **Ephemeral Tasks**, and optional **5-minute exclusive NVIDIA GPU leases**.

---

## Dual-Tier Node Architecture

One unified cross-platform codebase serves both core dedicated servers and community-donated PCs:

| Tier | Installer Flag / Env | Locked Hostname | Default Host Profile |
| :--- | :--- | :--- | :--- |
| **Community** *(default)* | `TINYBOX_NODE_TIER=community` | `com<id>-tinybox.aayushsrivastava.com` | PC-friendly: auto-throttle at CPU > 75% or RAM > 80%, Windows System Tray Pause/Gaming Mode, optional active hours. |
| **Dedicated** | `--dedicated` / `-Dedicated` | `node<id>-tinybox.aayushsrivastava.com` | 24/7 server profile: auto-throttle off by default, max container density. |

---

## Quickstart

### 1. Windows 10/11 PC (Background System Tray)

Requires [Docker Desktop](https://www.docker.com/products/docker-desktop/). Open PowerShell and run:

```powershell
git clone https://github.com/notaayushsrivastava/tinybox-framework.git $HOME\tinybox-framework
cd $HOME\tinybox-framework
.\install.ps1
```

- Starts silently at login via Windows Task Scheduler (`TinyBoxNodeTray`) with no terminal window.
- Right-click the mint cube icon in your System Tray anytime to **Pause Donations (Gaming Mode)**, **Force Stop All Containers**, **Check for Updates**, or **Open Logs**.
- Pass `-Dedicated` to configure a core `node<id>-tinybox.aayushsrivastava.com` host.

### 2. Docker Compose (Any OS, Zero Host Python)

```bash
git clone https://github.com/notaayushsrivastava/tinybox-framework.git
cd tinybox-framework
# Set WORKER_API_KEY, TINYBOX_NODE_TIER=community, TINYBOX_NODE_NAME=com1, and CLOUDFLARE_TUNNEL_TOKEN in .env
docker compose up -d
```

### 3. Debian 12 / Ubuntu 22.04+

```bash
git clone https://github.com/notaayushsrivastava/tinybox-framework.git ~/tinybox-framework
cd ~/tinybox-framework
bash install.sh              # Community node (com<id>-tinybox.aayushsrivastava.com)
# OR:
bash install.sh --dedicated  # Dedicated node (node<id>-tinybox.aayushsrivastava.com)
```

---

## Local CLI Controls

Control any running local node from PowerShell or Bash (loopback `127.0.0.1` only):

```bash
python src/cli.py status      # Live CPU%, RAM%, container count, tier, and pause state
python src/cli.py pause       # Soft drain (503 to new workloads while existing ones finish)
python src/cli.py resume      # Resume accepting workloads
python src/cli.py force-stop  # Immediately stop all running TinyBox containers
python src/cli.py update      # Check for updates, validate, and restart cleanly
```

---

## Auto-Updating & Rollback Safety

TinyBox Framework updates itself automatically with zero manual SSH:
1. **Periodic check:** Checks every `6` hours (`TINYBOX_UPDATE_INTERVAL_HOURS`), or immediately via Windows Tray, `python src/cli.py update`, or the TinyBox Admin Panel (`POST /system/update`).
2. **Drain-safe:** Automatically defers if an ephemeral task or 5-minute GPU lease is mid-run.
3. **Pre-flight validation & rollback:** Installs updated `requirements.txt` (only if changed) and runs `python -m py_compile src/*.py`. If any check fails, it immediately runs `git reset --hard <previous_sha>` and aborts the restart.
4. **Zero-downtime respawn:** Cleanly exits (`os._exit(0)`) so `systemd` (Linux) or `tray_windows.py` (Windows) respawns the worker in 2-3 seconds.

---

## Configuration Reference (`.env`)

| Variable | Default | Description |
| :--- | :--- | :--- |
| `WORKER_API_KEY` | *(generated)* | Shared secret for control-plane `X-API-Key` authentication. Never commit or post publicly. |
| `TINYBOX_NODE_TIER` | `community` | `community` (`com<id>`) or `dedicated` (`node<id>`). |
| `TINYBOX_NODE_NAME` | `com1` / `node1` | Locks external serving strictly to `{TINYBOX_NODE_NAME}-tinybox.aayushsrivastava.com`. |
| `TINYBOX_MAX_CONTAINERS` | `4` | Maximum concurrent persistent containers allowed on this machine. |
| `TINYBOX_AUTO_THROTTLE` | `true` (community) / `false` (dedicated) | Auto-pauses new workloads when host CPU or RAM exceeds thresholds. |
| `TINYBOX_MAX_CPU_PERCENT` | `75` | Host CPU% ceiling before auto-throttling new jobs. |
| `TINYBOX_MAX_RAM_PERCENT` | `80` | Host RAM% ceiling before auto-throttling new jobs. |
| `TINYBOX_ACTIVE_HOURS` | *(blank = 24/7)* | Optional local time window such as `22:00-08:00`. |
| `TINYBOX_AUTO_UPDATE` | `true` | Enable or disable automatic background updates. |
| `TINYBOX_UPDATE_CHANNEL` | `main` | Track `main` branch or tagged GitHub `release` versions. |
| `TINYBOX_GPU_ENABLED` | `false` | Enable exclusive 5-minute NVIDIA GPU leases (see [docs/gpu-node-setup.md](./docs/gpu-node-setup.md)). |
| `CLOUDFLARE_TUNNEL_TOKEN` | *(optional)* | Tunnel token managed automatically by Windows Tray or Docker Compose. |

---

## Security & Host Isolation

- **Zero exposed home ports:** Worker binds strictly to `127.0.0.1:8000` behind an outbound Cloudflare Tunnel.
- **Unprivileged containers:** Every guest workload runs with `cap_drop=["ALL"]`, `no-new-privileges:true`, strict RAM/CPU/PID limits, and read-only `/input` mounts for ephemeral tasks.
- **Spam protection:** Outbound TCP port `25` (SMTP) is blocked on Linux hosts via `iptables` (`DOCKER-USER` chain).

Want to donate spare hardware and earn a share of ad-renewal revenue? Visit **[tinybox.aayushsrivastava.com/donate](https://tinybox.aayushsrivastava.com/donate)** or read [CONTRIBUTING.md](./CONTRIBUTING.md) and [SECURITY.md](./SECURITY.md).
