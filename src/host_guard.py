import datetime
import json
import os
import re
import threading
from pathlib import Path
from typing import Callable, Optional, Tuple

try:
    import psutil
except ImportError:
    psutil = None  # type: ignore[assignment]
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

# Hardcoded control plane URL — this framework exclusively serves TinyBox.
CONTROL_PLANE_URL = "https://tinybox.aayushsrivastava.com"
BASE_DOMAIN = "tinybox.aayushsrivastava.com"

DEDICATED_NAME_RE = re.compile(r"^node[a-z0-9-]+$")
COMMUNITY_NAME_RE = re.compile(r"^com[a-z0-9-]+$")


def _resolve_tier_and_name() -> Tuple[str, str]:
    raw_tier = os.getenv("TINYBOX_NODE_TIER", "").strip().lower()
    raw_name = (
        os.getenv("TINYBOX_NODE_NAME", "").strip().lower()
        or os.getenv("TINYBOX_NODE_ID", "").strip().lower()
    )

    if raw_tier not in ("dedicated", "community"):
        if raw_name.startswith("node"):
            raw_tier = "dedicated"
        elif raw_name.startswith("com"):
            raw_tier = "community"
        else:
            raw_tier = "community"

    prefix = "node" if raw_tier == "dedicated" else "com"
    if not raw_name:
        raw_name = f"{prefix}1"
    elif not raw_name.startswith(prefix):
        # Allow shorthand like TINYBOX_NODE_ID=3 -> node3 or com3
        cleaned = re.sub(r"[^a-z0-9-]", "-", raw_name).strip("-") or "1"
        raw_name = f"{prefix}{cleaned}"

    pattern = DEDICATED_NAME_RE if raw_tier == "dedicated" else COMMUNITY_NAME_RE
    if not pattern.match(raw_name):
        raise ValueError(
            f"Invalid TINYBOX_NODE_NAME '{raw_name}' for tier '{raw_tier}'. "
            f"Expected prefix '{prefix}' followed by lowercase letters, digits, or hyphens."
        )

    return raw_tier, raw_name


NODE_TIER, NODE_NAME = _resolve_tier_and_name()
EXPECTED_HOSTNAME = f"{NODE_NAME}-{BASE_DOMAIN}"

# Tier-aware host protection defaults:
# - community PCs default to auto-throttle ON (CPU > 75% or RAM > 80%)
# - dedicated servers default to auto-throttle OFF (24/7 max utilization)
_default_throttle = "true" if NODE_TIER == "community" else "false"
AUTO_THROTTLE_ENABLED = os.getenv("TINYBOX_AUTO_THROTTLE", _default_throttle).lower() in (
    "1",
    "true",
    "yes",
)
MAX_CPU_PERCENT = float(os.getenv("TINYBOX_MAX_CPU_PERCENT", "75"))
MAX_RAM_PERCENT = float(os.getenv("TINYBOX_MAX_RAM_PERCENT", "80"))
MAX_TOTAL_RAM_MB = max(0, int(os.getenv("TINYBOX_MAX_TOTAL_RAM_MB", "0")))
ACTIVE_HOURS_SPEC = os.getenv("TINYBOX_ACTIVE_HOURS", "").strip()

_state_lock = threading.Lock()
_state_file: Optional[Path] = None
_paused = False


def init_host_state(data_dir: Path) -> None:
    global _state_file, _paused
    _state_file = data_dir / "node_state.json"
    if _state_file.exists():
        try:
            payload = json.loads(_state_file.read_text(encoding="utf-8"))
            _paused = bool(payload.get("paused", False))
        except Exception:
            _paused = False


def is_paused() -> bool:
    with _state_lock:
        return _paused


def set_paused(value: bool) -> None:
    global _paused
    with _state_lock:
        _paused = bool(value)
        if _state_file:
            _state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = _state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"paused": _paused}, indent=2), encoding="utf-8")
            os.replace(tmp, _state_file)


def _is_within_active_hours(spec: str = ACTIVE_HOURS_SPEC) -> bool:
    """Checks HH:MM-HH:MM local time window (supports overnight wraparound like 22:00-08:00)."""
    if not spec:
        return True
    m = re.match(r"^(\d{2}):(\d{2})-(\d{2}):(\d{2})$", spec.strip())
    if not m:
        return True
    sh, sm, eh, em = (int(x) for x in m.groups())
    now = datetime.datetime.now()
    cur = now.hour * 60 + now.minute
    start = sh * 60 + sm
    end = eh * 60 + em
    if start <= end:
        return start <= cur < end
    return cur >= start or cur < end


def get_host_metrics() -> dict:
    if psutil is None:
        return {
            "host_cpu_percent": 0.0,
            "host_ram_percent": 0.0,
            "host_ram_total_mb": 0,
            "host_ram_available_mb": 0,
        }
    cpu = psutil.cpu_percent(interval=None)
    vm = psutil.virtual_memory()
    return {
        "host_cpu_percent": round(cpu, 1),
        "host_ram_percent": round(vm.percent, 1),
        "host_ram_total_mb": int(vm.total / (1024 * 1024)),
        "host_ram_available_mb": int(vm.available / (1024 * 1024)),
    }


def check_can_accept_workload(
    requested_mem_mb: int = 0,
    current_allocated_mem_mb: int = 0,
) -> Tuple[bool, Optional[str]]:
    if is_paused():
        return False, f"Node {NODE_NAME} is paused by host owner (soft drain active)."
    if not _is_within_active_hours():
        return False, f"Node {NODE_NAME} is outside configured active hours ({ACTIVE_HOURS_SPEC})."
    if MAX_TOTAL_RAM_MB > 0 and (current_allocated_mem_mb + requested_mem_mb) > MAX_TOTAL_RAM_MB:
        return (
            False,
            f"Node {NODE_NAME} RAM budget reached ({current_allocated_mem_mb}/{MAX_TOTAL_RAM_MB} MB).",
        )
    if AUTO_THROTTLE_ENABLED:
        metrics = get_host_metrics()
        if metrics["host_cpu_percent"] > MAX_CPU_PERCENT:
            return (
                False,
                f"Host PC busy (CPU {metrics['host_cpu_percent']}% > {MAX_CPU_PERCENT}%).",
            )
        if metrics["host_ram_percent"] > MAX_RAM_PERCENT:
            return (
                False,
                f"Host PC busy (RAM {metrics['host_ram_percent']}% > {MAX_RAM_PERCENT}%).",
            )
    return True, None


def _strip_port(host_header: str) -> str:
    host = (host_header or "").strip().lower()
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.split(":", 1)[0]


def is_loopback_host(host_header: str) -> bool:
    return _strip_port(host_header) in ("127.0.0.1", "localhost", "[::1]")


def is_allowed_host(host_header: str, path: str, client_host: Optional[str]) -> bool:
    """
    Strictly locks external serving to EXPECTED_HOSTNAME ({NODE_NAME}-tinybox.aayushsrivastava.com).
    Loopback (127.0.0.1/localhost) is allowed ONLY for /health and /local/* when called locally.
    """
    host = _strip_port(host_header)
    if host == EXPECTED_HOSTNAME:
        return True
    if is_loopback_host(host_header) and (
        path in ("/", "/health") or path.startswith("/local/")
    ):
        if client_host in (None, "127.0.0.1", "::1", "localhost", "testclient"):
            return True
    return False


class TinyBoxHostLockMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        host_header = request.headers.get("host", "")
        client_host = request.client.host if request.client else None
        if not is_allowed_host(host_header, request.url.path, client_host):
            return JSONResponse(
                status_code=403,
                content={
                    "detail": f"This TinyBox node exclusively serves https://{EXPECTED_HOSTNAME}"
                },
            )
        return await call_next(request)


def create_local_control_router(
    get_container_count: Callable[[], int],
    force_stop_all_fn: Callable[[], int],
) -> APIRouter:
    router = APIRouter(prefix="/local")

    def _require_loopback(request: Request) -> None:
        host_header = request.headers.get("host", "")
        client_host = request.client.host if request.client else None
        if not is_loopback_host(host_header) or client_host not in (
            None,
            "127.0.0.1",
            "::1",
            "localhost",
            "testclient",
        ):
            raise HTTPException(
                status_code=403,
                detail="Local control endpoints are restricted to 127.0.0.1.",
            )

    @router.get("/status")
    def local_status(request: Request):
        _require_loopback(request)
        ok, reason = check_can_accept_workload()
        metrics = get_host_metrics()
        return {
            "node": NODE_NAME,
            "node_tier": NODE_TIER,
            "expected_hostname": EXPECTED_HOSTNAME,
            "control_plane": CONTROL_PLANE_URL,
            "paused": is_paused(),
            "accepting_workloads": ok,
            "pause_reason": reason,
            "auto_throttle": AUTO_THROTTLE_ENABLED,
            "active_hours": ACTIVE_HOURS_SPEC or "24/7",
            "running_containers": get_container_count(),
            **metrics,
        }

    @router.post("/pause")
    def local_pause(request: Request):
        _require_loopback(request)
        set_paused(True)
        return {"ok": True, "paused": True, "node": NODE_NAME}

    @router.post("/resume")
    def local_resume(request: Request):
        _require_loopback(request)
        set_paused(False)
        return {"ok": True, "paused": False, "node": NODE_NAME}

    @router.post("/force-stop-all")
    def local_force_stop(request: Request):
        _require_loopback(request)
        set_paused(True)
        stopped = force_stop_all_fn()
        return {"ok": True, "paused": True, "stopped_containers": stopped}

    return router
