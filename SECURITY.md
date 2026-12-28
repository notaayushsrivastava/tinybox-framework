# Security Policy

## Supported Versions

| Version | Supported |
| :--- | :--- |
| `1.0.x` | Yes |

## Security Model

TinyBox Framework is designed to run untrusted user containers on shared or personal hardware with defense-in-depth:

1. **Localhost Binding:** The API binds to `127.0.0.1:8000` by default and should only be exposed through an authenticated tunnel (such as Cloudflare Tunnel) behind a server-side control plane.
2. **Header Authentication:** Every endpoint except `GET /health` requires `X-API-Key` verified with timing-safe comparison against `WORKER_API_KEY`.
3. **Container Sandbox:** All containers run with `CapDrop: ["ALL"]`, `no-new-privileges:true`, strict memory/swap caps, `0.5 vCPU`, `100 PIDs`, and an allowlist of official Alpine images.
4. **Network Hardening:** `scripts/harden-firewall.sh` drops outbound TCP port `25` in the `DOCKER-USER` iptables chain.
5. **Filesystem Jail:** The file manager resolves and validates all paths inside `<TINYBOX_DATA_DIR>/volumes/<container_name>` to prevent directory traversal.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities. Instead, use GitHub's private Security Advisories feature on this repository or contact the maintainers privately with reproduction steps and affected versions.
