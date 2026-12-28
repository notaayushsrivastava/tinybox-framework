# Changelog

All notable changes to **TinyBox Framework** are documented in this file.

## [1.0.0] - 2026-12-28

### Added
- Initial open-source release of **TinyBox Framework**.
- FastAPI + `docker-py` worker daemon (`src/main.py`) with hardened container caps (`128m`/`256m`/`512m` RAM, `0.5 vCPU`, `100 PIDs`, `CapDrop: ALL`, `no-new-privileges:true`).
- Interactive WebSocket PTY terminal authenticated via short-lived HMAC tickets.
- Jailed `/app` file manager with 512 MB per-container volume quota.
- Sandboxed Git clone and `tinybox.json` build/deploy pipeline.
- Per-container OS `crontab` auto-expiry handler (`src/expire_container.py`).
- One-command Debian/Ubuntu installer (`install.sh`) with TinyBox branding, systemd unit template (`systemd/tinybox-framework.service`), firewall hardening (`DOCKER-USER` port 25 block), optional ZRAM swap, laptop lid-sleep disable, and Cloudflare Tunnel setup.
