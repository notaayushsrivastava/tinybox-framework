"""Cross-platform CLI for controlling a local TinyBox Framework node."""
import json
import os
import sys
import urllib.request

PORT = int(os.getenv("TINYBOX_PORT", "8000"))
BASE = f"http://127.0.0.1:{PORT}"


def call(path: str, method: str = "GET") -> None:
    req = urllib.request.Request(f"{BASE}{path}", method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as res:
            data = json.loads(res.read().decode("utf-8"))
            print(json.dumps(data, indent=2))
    except Exception as exc:
        print(f"Error contacting local TinyBox node at {BASE}: {exc}", file=sys.stderr)
        sys.exit(1)


def main() -> None:
    cmd = sys.argv[1].lower() if len(sys.argv) > 1 else "status"
    if cmd == "status":
        call("/local/status", "GET")
    elif cmd == "pause":
        call("/local/pause", "POST")
    elif cmd == "resume":
        call("/local/resume", "POST")
    elif cmd in ("force-stop", "stop-all"):
        call("/local/force-stop-all", "POST")
    elif cmd == "update":
        call("/local/update", "POST")
    else:
        print("Usage: python src/cli.py [status|pause|resume|force-stop|update]")
        sys.exit(2)


if __name__ == "__main__":
    main()
