#!/usr/bin/env bash
# Disables lid-close suspend so repurposed laptops stay online 24/7 with the lid shut.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run as root (sudo bash scripts/disable-lid-sleep.sh)"
  exit 1
fi

mkdir -p /etc/systemd/logind.conf.d
cat <<'EOF' > /etc/systemd/logind.conf.d/tinybox-headless.conf
[Login]
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
HandleLidSwitchDocked=ignore
EOF

systemctl restart systemd-logind
echo "[tinybox-framework] Lid-close suspend disabled for 24/7 headless operation."
