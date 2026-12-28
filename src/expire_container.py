#!/usr/bin/env python3
"""
Invoked by the host OS crontab when a TinyBox container reaches expires_at.
Verifies expiration in <TINYBOX_DATA_DIR>/expirations.json, runs `docker stop -t 5`,
and removes its tagged `# tinybox-expire:<id>` entry from crontab.
"""
import datetime
import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

import docker
from docker.errors import NotFound

DATA_DIR = Path(
    os.getenv("TINYBOX_DATA_DIR", str(Path(__file__).resolve().parent.parent / "data"))
)
EXPIRATIONS_FILE = DATA_DIR / "expirations.json"
LOCK_FILE = DATA_DIR / ".expirations.lock"


def remove_cron_tag(container_id: str) -> None:
    tag = f"# tinybox-expire:{container_id}"
    proc = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    lines = proc.stdout.splitlines() if proc.returncode == 0 else []
    filtered = [line for line in lines if tag not in line]
    new_tab = ("\n".join(filtered) + "\n") if filtered else ""
    subprocess.run(["crontab", "-"], input=new_tab, text=True, check=False)


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: expire_container.py <container_id>", file=sys.stderr)
        sys.exit(1)

    container_id = sys.argv[1].strip()
    now = datetime.datetime.now(datetime.timezone.utc)

    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK_FILE, "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        ledger = {}
        if EXPIRATIONS_FILE.exists():
            try:
                ledger = json.loads(EXPIRATIONS_FILE.read_text(encoding="utf-8"))
            except Exception:
                ledger = {}

        iso = ledger.get(container_id)
        if iso:
            try:
                exp_dt = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=datetime.timezone.utc)
                # Guard against premature firing (e.g., if renewed just before cron fired)
                if exp_dt > now + datetime.timedelta(seconds=30):
                    print(f"[{now.isoformat()}] Skipping {container_id}: renewed until {iso}")
                    return
            except Exception:
                pass

        try:
            client = docker.from_env()
            c = client.containers.get(container_id)
            if c.labels.get("managed-by") in ("vps-worker", "tinybox-node", "tinybox-framework"):
                c.reload()
                if c.status == "running":
                    c.stop(timeout=5)
                    print(f"[{now.isoformat()}] Auto-stopped expired container {container_id} ({c.name})")
                else:
                    print(f"[{now.isoformat()}] Container {container_id} already {c.status}")
        except NotFound:
            print(f"[{now.isoformat()}] Container {container_id} not found; cleaning cron")
        except Exception as exc:
            print(f"[{now.isoformat()}] Error stopping {container_id}: {exc}", file=sys.stderr)

        ledger.pop(container_id, None)
        EXPIRATIONS_FILE.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
        remove_cron_tag(container_id)


if __name__ == "__main__":
    main()
