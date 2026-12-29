"""
TinyBox Framework — Silent Windows System Tray Launcher
Run via `pythonw.exe src/tray_windows.py` (no console window).
Manages uvicorn (127.0.0.1:8000) and optional cloudflared tunnel in the background,
and exposes Pause Donations (Gaming Mode), Resume, Force Stop All, and Logs.
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw
import pystray

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
DATA_DIR = Path(os.getenv("TINYBOX_DATA_DIR", str(ROOT_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)
ENV_FILE = ROOT_DIR / ".env"

WORKER_PORT = int(os.getenv("TINYBOX_PORT", "8000"))
LOCAL_BASE = f"http://127.0.0.1:{WORKER_PORT}"


def _load_env_file() -> dict:
    env = os.environ.copy()
    if ENV_FILE.exists():
        for raw in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    env["PYTHONPATH"] = str(SRC_DIR)
    return env


def _make_icon_image(color: str) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (12, 13, 13, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((6, 6, 58, 58), radius=12, outline=color, width=5)
    draw.polygon([(32, 16), (48, 25), (48, 41), (32, 50), (16, 41), (16, 25)], outline=color, width=4)
    return img


def _local_request(path: str, method: str = "GET") -> dict:
    req = urllib.request.Request(f"{LOCAL_BASE}{path}", method=method)
    with urllib.request.urlopen(req, timeout=3) as res:
        return json.loads(res.read().decode("utf-8"))


class TinyBoxTrayApp:
    def __init__(self) -> None:
        self.env = _load_env_file()
        self.worker_proc: subprocess.Popen | None = None
        self.tunnel_proc: subprocess.Popen | None = None
        self.status_text = "Starting TinyBox node..."
        self.paused = False
        self.running = True
        self.icon: pystray.Icon | None = None

    def _spawn_worker_only(self) -> None:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        py_exe = Path(sys.executable)
        if py_exe.name.lower() == "pythonw.exe":
            py_console = py_exe.with_name("python.exe")
            if py_console.exists():
                py_exe = py_console

        log_path = DATA_DIR / "worker.log"
        log_file = open(log_path, "a", encoding="utf-8")

        self.worker_proc = subprocess.Popen(
            [
                str(py_exe),
                "-m",
                "uvicorn",
                "main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(WORKER_PORT),
            ],
            cwd=str(SRC_DIR),
            env=self.env,
            stdout=log_file,
            stderr=log_file,
            creationflags=creationflags,
        )

    def start_background_processes(self) -> None:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._spawn_worker_only()

        tunnel_token = self.env.get("CLOUDFLARE_TUNNEL_TOKEN", "").strip()
        if tunnel_token:
            tunnel_log = open(DATA_DIR / "cloudflared.log", "a", encoding="utf-8")
            try:
                self.tunnel_proc = subprocess.Popen(
                    ["cloudflared", "tunnel", "--no-autoupdate", "run", "--token", tunnel_token],
                    cwd=str(ROOT_DIR),
                    stdout=tunnel_log,
                    stderr=tunnel_log,
                    creationflags=creationflags,
                )
            except FileNotFoundError:
                pass

    def stop_background_processes(self) -> None:
        self.running = False
        for proc in (self.tunnel_proc, self.worker_proc):
            if proc and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

    def _poll_status_loop(self) -> None:
        while self.running:
            # Respawn uvicorn automatically after a self-update exit or transient crash
            if self.worker_proc and self.worker_proc.poll() is not None:
                self.status_text = "Restarting TinyBox worker..."
                time.sleep(2)
                if self.running:
                    self._spawn_worker_only()
            try:
                data = _local_request("/local/status")
                self.paused = bool(data.get("paused", False))
                host = data.get("expected_hostname", "tinybox")
                cnt = data.get("running_containers", 0)
                cpu = data.get("host_cpu_percent", 0)
                state = "Paused (Gaming Mode)" if self.paused else (
                    "Active" if data.get("accepting_workloads") else "Throttled"
                )
                self.status_text = f"{host} | {state} | {cnt} active | CPU {cpu}%"
                if self.icon:
                    color = "#FBBF24" if self.paused else (
                        "#00E599" if data.get("accepting_workloads") else "#F59E0B"
                    )
                    self.icon.icon = _make_icon_image(color)
                    self.icon.title = self.status_text
                    self.icon.update_menu()
            except Exception:
                self.status_text = "TinyBox node starting or Docker offline..."
                if self.icon:
                    self.icon.icon = _make_icon_image("#6D7078")
                    self.icon.title = self.status_text
            time.sleep(5)

    def on_toggle_pause(self, _icon, _item) -> None:
        try:
            _local_request("/local/resume" if self.paused else "/local/pause", method="POST")
        except Exception:
            pass

    def on_force_stop(self, _icon, _item) -> None:
        try:
            _local_request("/local/force-stop-all", method="POST")
        except Exception:
            pass

    def on_check_updates(self, _icon, _item) -> None:
        try:
            _local_request("/local/update", method="POST")
        except Exception:
            pass

    def on_open_logs(self, _icon, _item) -> None:
        if os.name == "nt":
            os.startfile(str(DATA_DIR))

    def on_quit(self, icon, _item) -> None:
        self.stop_background_processes()
        icon.stop()

    def run(self) -> None:
        self.start_background_processes()
        menu = pystray.Menu(
            pystray.MenuItem(lambda _: self.status_text, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda _: "Resume Donations" if self.paused else "Pause Donations (Gaming Mode)",
                self.on_toggle_pause,
            ),
            pystray.MenuItem("Force Stop All Containers", self.on_force_stop),
            pystray.MenuItem("Check for Updates", self.on_check_updates),
            pystray.MenuItem("Open Logs Folder", self.on_open_logs),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit TinyBox Node", self.on_quit),
        )
        self.icon = pystray.Icon(
            "TinyBoxNode",
            _make_icon_image("#00E599"),
            "TinyBox Node",
            menu,
        )
        threading.Thread(target=self._poll_status_loop, daemon=True).start()
        self.icon.run()


if __name__ == "__main__":
    TinyBoxTrayApp().run()
