#!/usr/bin/env bash
# ==============================================================================
# TinyBox Framework Installer (Debian 12 / Ubuntu 22.04+)
# Official community node installer for https://tinybox.aayushsrivastava.com
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_USER="${SUDO_USER:-$USER}"
NODE_TIER="community"
NODE_PREFIX="com"
for arg in "$@"; do
  if [[ "$arg" == "--dedicated" ]]; then
    NODE_TIER="dedicated"
    NODE_PREFIX="node"
  fi
done
NODE_NAME_DEFAULT="${NODE_PREFIX}1"

# Detect host hardware specs to suggest a safe donor container cap
CPU_CORES="$(nproc 2>/dev/null || echo 2)"
TOTAL_RAM_MB="$(awk '/MemTotal/ {printf "%d", $2/1024}' /proc/meminfo 2>/dev/null || echo 4096)"
TOTAL_RAM_GB="$(( (TOTAL_RAM_MB + 512) / 1024 ))"
FREE_DISK_GB="$(df -BG --output=avail "${SCRIPT_DIR}" 2>/dev/null | tail -n 1 | tr -dc '0-9' || echo 20)"
SUGGESTED_MAX="$(( TOTAL_RAM_GB > 2 ? TOTAL_RAM_GB : 2 ))"

# TinyBox Brand ANSI Palette (#00E599 mint, #FBBF24 amber, neutral dim)
if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then
  MINT='\033[38;2;0;229;153m'
  AMBER='\033[38;2;251;191;36m'
  BOLD='\033[1m'
  DIM='\033[2m'
  RESET='\033[0m'
else
  MINT='' AMBER='' BOLD='' DIM='' RESET=''
fi

printf "\n"
printf "${MINT}${BOLD}   ╔════════════════════════════════════════════════════╗${RESET}\n"
printf "${MINT}${BOLD}   ║   ◆  TinyBox Framework  ${AMBER}●${MINT}  Community Node Setup    ║${RESET}\n"
printf "${MINT}${BOLD}   ╚════════════════════════════════════════════════════╝${RESET}\n"
printf "${DIM}   Official node runtime for https://tinybox.aayushsrivastava.com${RESET}\n\n"
printf "   Install directory: %s\n" "${SCRIPT_DIR}"
printf "   Service user:      %s\n" "${RUN_USER}"
printf "   Detected hardware: %s vCPU / %s GB RAM / %s GB free disk\n\n" \
  "${CPU_CORES}" "${TOTAL_RAM_GB}" "${FREE_DISK_GB}"

# 1. Base packages
printf "${MINT}[1/7]${RESET} Installing system prerequisites...\n"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
  python3 python3-venv python3-pip curl ca-certificates git iptables iptables-persistent

# 2. Docker Engine
if ! command -v docker >/dev/null 2>&1; then
  printf "${MINT}[2/7]${RESET} Installing Docker Engine...\n"
  curl -fsSL https://get.docker.com | sudo sh
else
  printf "${MINT}[2/7]${RESET} Docker Engine already installed.\n"
fi
sudo systemctl enable --now docker
sudo usermod -aG docker "${RUN_USER}" || true

# 3. Pre-pull official Alpine runtimes
printf "${MINT}[3/7]${RESET} Pre-pulling TinyBox runtime images (node, python, alpine)...\n"
sudo docker pull node:20-alpine
sudo docker pull python:3.12-alpine
sudo docker pull alpine:latest

# 4. Python virtualenv & dependencies
printf "${MINT}[4/7]${RESET} Setting up Python virtual environment...\n"
python3 -m venv "${SCRIPT_DIR}/venv"
"${SCRIPT_DIR}/venv/bin/pip" install --quiet --upgrade pip
"${SCRIPT_DIR}/venv/bin/pip" install --quiet -r "${SCRIPT_DIR}/requirements.txt"
chmod +x "${SCRIPT_DIR}/src/expire_container.py"

# 5. Generate .env if missing
printf "${MINT}[5/7]${RESET} Configuring .env (tier: %s)...\n" "${NODE_TIER}"
if [[ ! -f "${SCRIPT_DIR}/.env" ]]; then
  read -r -p "Node name (${NODE_PREFIX}<id>) [${NODE_NAME_DEFAULT}]: " INPUT_NODE_NAME
  NODE_NAME="${INPUT_NODE_NAME:-$NODE_NAME_DEFAULT}"
  if [[ "${NODE_NAME}" != "${NODE_PREFIX}"* ]]; then
    NODE_NAME="${NODE_PREFIX}${NODE_NAME}"
  fi

  read -r -p "Max containers to donate on this machine [${SUGGESTED_MAX}]: " INPUT_MAX_CONTAINERS
  MAX_CONTAINERS="${INPUT_MAX_CONTAINERS:-$SUGGESTED_MAX}"
  GENERATED_KEY="$(openssl rand -hex 32)"
  AUTO_THROTTLE="$( [[ "${NODE_TIER}" == "dedicated" ]] && echo "false" || echo "true" )"

  cat <<EOF > "${SCRIPT_DIR}/.env"
WORKER_API_KEY=${GENERATED_KEY}
TINYBOX_NODE_TIER=${NODE_TIER}
TINYBOX_NODE_NAME=${NODE_NAME}
TINYBOX_MAX_CONTAINERS=${MAX_CONTAINERS}
TINYBOX_AUTO_THROTTLE=${AUTO_THROTTLE}
TINYBOX_MAX_CPU_PERCENT=75
TINYBOX_MAX_RAM_PERCENT=80
TINYBOX_HOST=127.0.0.1
TINYBOX_PORT=8000
TINYBOX_DATA_DIR=${SCRIPT_DIR}/data
TINYBOX_MAX_VOLUME_MB=512
EOF
  chmod 600 "${SCRIPT_DIR}/.env"
  printf "   Created %s/.env (chmod 600).\n" "${SCRIPT_DIR}"
  printf "   Expected hostname: https://%s-tinybox.aayushsrivastava.com\n" "${NODE_NAME}"
else
  printf "   Using existing %s/.env.\n" "${SCRIPT_DIR}"
  NODE_NAME="$(grep -E '^TINYBOX_NODE_NAME=' "${SCRIPT_DIR}/.env" | cut -d= -f2- || echo "${NODE_NAME_DEFAULT}")"
  MAX_CONTAINERS="$(grep -E '^TINYBOX_MAX_CONTAINERS=' "${SCRIPT_DIR}/.env" | cut -d= -f2- || echo "${SUGGESTED_MAX}")"
  GENERATED_KEY="(kept existing key in .env)"
fi

mkdir -p "${SCRIPT_DIR}/data/volumes"

# 6. Firewall hardening (block outbound SMTP port 25)
printf "${MINT}[6/7]${RESET} Hardening Docker firewall (blocking outbound port 25)...\n"
sudo bash "${SCRIPT_DIR}/scripts/harden-firewall.sh"

# Optional laptop / low-RAM tweaks
read -r -p "Enable ZRAM compressed swap (recommended for <=4 GB RAM)? [y/N]: " DO_ZRAM
if [[ "${DO_ZRAM}" =~ ^[Yy]$ ]]; then
  sudo bash "${SCRIPT_DIR}/scripts/setup-zram.sh"
fi

read -r -p "Disable lid-close sleep (for headless laptops)? [y/N]: " DO_LID
if [[ "${DO_LID}" =~ ^[Yy]$ ]]; then
  sudo bash "${SCRIPT_DIR}/scripts/disable-lid-sleep.sh"
fi

# 7. Install systemd service
printf "${MINT}[7/7]${RESET} Installing systemd service (tinybox-framework.service)...\n"
sed \
  -e "s|__TINYBOX_USER__|${RUN_USER}|g" \
  -e "s|__TINYBOX_DIR__|${SCRIPT_DIR}|g" \
  "${SCRIPT_DIR}/systemd/tinybox-framework.service" | sudo tee /etc/systemd/system/tinybox-framework.service >/dev/null

sudo systemctl daemon-reload
sudo systemctl enable --now tinybox-framework
sleep 2

printf "\n${MINT}=== Verifying Local Health ===${RESET}\n"
curl -fsS http://127.0.0.1:8000/health && printf "\n"

read -r -p "Configure Cloudflare Tunnel now (zero home port forwarding)? [y/N]: " DO_CF
if [[ "${DO_CF}" =~ ^[Yy]$ ]]; then
  bash "${SCRIPT_DIR}/scripts/setup-cloudflared.sh"
fi

printf "\n${MINT}${BOLD}====================================================${RESET}\n"
printf "${MINT}${BOLD}  TinyBox Framework Node Ready!${RESET}\n"
printf "${MINT}${BOLD}====================================================${RESET}\n"
printf "  Control Plane:  https://tinybox.aayushsrivastava.com\n"
printf "  Node Name:      %s\n" "${NODE_NAME}"
printf "  Hardware:       %s vCPU / %s GB RAM / %s GB free\n" "${CPU_CORES}" "${TOTAL_RAM_GB}" "${FREE_DISK_GB}"
printf "  Donor Capacity: %s containers max\n" "${MAX_CONTAINERS}"
printf "  Service:        sudo systemctl status tinybox-framework\n"
printf "  Logs:           sudo journalctl -u tinybox-framework -f\n"
printf "  Local Health:   http://127.0.0.1:8000/health\n"
printf "  WORKER_API_KEY: ${AMBER}%s${RESET}\n" "${GENERATED_KEY}"
printf "${MINT}${BOLD}====================================================${RESET}\n"
printf "${AMBER}  Donating this node to tinybox.aayushsrivastava.com?${RESET}\n"
printf "  1. Open a 'Donate a Node' issue on GitHub with your hardware specs above.\n"
printf "  2. ${BOLD}NEVER paste WORKER_API_KEY publicly.${RESET} Share it privately once approved.\n\n"
