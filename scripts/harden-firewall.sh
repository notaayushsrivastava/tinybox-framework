#!/usr/bin/env bash
# Blocks outbound SMTP (TCP port 25) from all Docker containers via DOCKER-USER
# to prevent spam abuse and protect host IP reputation.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run as root (sudo bash scripts/harden-firewall.sh)"
  exit 1
fi

if ! command -v iptables >/dev/null 2>&1; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq iptables iptables-persistent
fi

# Ensure DOCKER-USER chain exists (created by Docker Engine)
iptables -N DOCKER-USER 2>/dev/null || true

if ! iptables -C DOCKER-USER -p tcp --dport 25 -j DROP 2>/dev/null; then
  iptables -I DOCKER-USER 1 -p tcp --dport 25 -j DROP
  echo "[tinybox-framework] Blocked outbound TCP port 25 in DOCKER-USER."
else
  echo "[tinybox-framework] Outbound TCP port 25 already blocked in DOCKER-USER."
fi

if command -v ip6tables >/dev/null 2>&1; then
  ip6tables -N DOCKER-USER 2>/dev/null || true
  if ! ip6tables -C DOCKER-USER -p tcp --dport 25 -j DROP 2>/dev/null; then
    ip6tables -I DOCKER-USER 1 -p tcp --dport 25 -j DROP
    echo "[tinybox-framework] Blocked IPv6 outbound TCP port 25 in DOCKER-USER."
  fi
fi

if command -v netfilter-persistent >/dev/null 2>&1; then
  netfilter-persistent save
  echo "[tinybox-framework] Persisted iptables rules via netfilter-persistent."
else
  echo "[tinybox-framework] Tip: install iptables-persistent to persist rules across reboots."
fi
