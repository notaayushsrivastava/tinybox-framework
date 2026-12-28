#!/usr/bin/env bash
# Configures ZRAM compressed swap (ideal for 2-4 GB RAM laptops / SBCs).
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run as root (sudo bash scripts/setup-zram.sh)"
  exit 1
fi

apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq zram-tools

cat <<'EOF' > /etc/default/zramswap
ALGO=lz4
PERCENT=50
PRIORITY=100
EOF

systemctl enable --now zramswap
echo "[tinybox-framework] ZRAM swap enabled (50% RAM, lz4)."
swapon --show
