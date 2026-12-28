# Contributing to TinyBox Framework

Thank you for contributing to **TinyBox Framework**.

## Local Development

1. Fork and clone the repository:
   ```bash
   git clone https://github.com/<your-username>/tinybox-framework.git
   cd tinybox-framework
   ```
2. Create a virtual environment and install dependencies:
   ```bash
   python3 -m venv venv
   ./venv/bin/pip install -r requirements.txt
   ```
3. Copy `.env.example` to `.env` (`chmod 600 .env`) and set a local `WORKER_API_KEY`.
4. Start the daemon locally (requires Docker Engine running):
   ```bash
   set -a && source .env && set +a
   cd src && ../venv/bin/uvicorn main:app --host 127.0.0.1 --port 8000 --reload
   ```

## Checks Before Opening a Pull Request

- Run Python syntax validation:
  ```bash
  python3 -m py_compile src/main.py src/expire_container.py
  ```
- Run Bash syntax validation on all scripts:
  ```bash
  bash -n install.sh scripts/*.sh
  ```
- Never commit `.env`, real API keys, private tunnels, or host-specific credentials.
- Preserve container isolation defaults (`CapDrop: ALL`, `no-new-privileges:true`, memory/CPU/PID limits, and outbound port 25 blocking).
