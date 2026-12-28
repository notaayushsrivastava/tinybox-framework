#!/usr/bin/env bash
# Installs cloudflared and guides you through connecting a Cloudflare Tunnel
# to http://127.0.0.1:8000 with zero home router port forwarding.
set -euo pipefail

if ! command -v cloudflared >/dev/null 2>&1; then
  echo "[tinybox-framework] Installing cloudflared..."
  ARCH="$(dpkg --print-architecture)"
  curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${ARCH}.deb" -o /tmp/cloudflared.deb
  sudo dpkg -i /tmp/cloudflared.deb
  rm -f /tmp/cloudflared.deb
fi

echo ""
echo "=== Cloudflare Tunnel Setup ==="
echo "Recommended (Zero-Trust Dashboard Token):"
echo "  1. Open Cloudflare Zero Trust -> Networks -> Tunnels -> Create a tunnel"
echo "  2. Route your hostname (e.g. node2.yourdomain.com) -> http://127.0.0.1:8000"
echo "  3. Copy the tunnel token and paste it below (or press Enter to skip)."
echo ""
read -r -p "Cloudflare Tunnel Token (leave blank to skip): " CF_TOKEN

if [[ -n "${CF_TOKEN}" ]]; then
  sudo cloudflared service install "${CF_TOKEN}"
  sudo systemctl enable --now cloudflared
  echo "[tinybox-framework] cloudflared service installed and started."
else
  echo "[tinybox-framework] Skipped token install. Run 'sudo cloudflared service install <TOKEN>' anytime."
fi
