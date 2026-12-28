---
name: Donate a Hardware Node
about: Volunteer an unused laptop, PC, Raspberry Pi, or VPS to tinybox.aayushsrivastava.com
title: "[donate-node] "
labels: community-node
---

> **SECURITY WARNING:** Do **NOT** paste your `WORKER_API_KEY`, Cloudflare Tunnel token, or SSH credentials in this public issue! We will reach out privately once approved.

## Hardware Specifications
- **Proposed Node Name:** (e.g. `community-in-1`, `community-eu-1`)
- **CPU / Architecture:** (e.g. Intel i3-6006U `x86_64`, Raspberry Pi 5 `arm64`)
- **RAM:** (e.g. 4 GB + ZRAM)
- **Free Disk Space:** (e.g. 120 GB SSD)
- **OS:** (e.g. Debian 12, Ubuntu 24.04)
- **Max Containers (`TINYBOX_MAX_CONTAINERS`):** (e.g. 4)

## Location & Uptime
- **Approximate Region:** (e.g. India, EU-West, US-East)
- **Expected Uptime:** (e.g. 24/7 plugged-in laptop / home server / VPS)

## Setup Checklist
- [ ] Ran `bash install.sh` successfully
- [ ] `curl http://127.0.0.1:8000/health` returns `{"status": "ok", ...}`
- [ ] Outbound port 25 firewall rule applied (`scripts/harden-firewall.sh`)
- [ ] Ready to connect via Cloudflare Tunnel (no home port forwarding required)

## Best Way to Reach You Privately
(e.g. GitHub handle, Discord username, or email so we can coordinate the Cloudflare Tunnel & `WORKER_API_KEY` handoff privately)
