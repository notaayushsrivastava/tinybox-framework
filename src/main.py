import asyncio
import base64
from contextlib import asynccontextmanager
import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import docker
from docker.errors import APIError, NotFound
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Security,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field

from gpu_leases import create_gpu_router, get_gpu_health_fields, gpu_lock
from ephemeral_tasks import active_tasks, create_ephemeral_tasks_router
from updater import (
    create_updater_router,
    get_updater_health_fields,
    periodic_update_loop,
)
from easter_egg import create_easter_egg_router
from host_guard import (
    CONTROL_PLANE_URL,
    EXPECTED_HOSTNAME,
    NODE_NAME,
    NODE_TIER,
    TinyBoxHostLockMiddleware,
    check_can_accept_workload,
    create_local_control_router,
    get_host_metrics,
    init_host_state,
    is_paused,
)

# Configuration (100% portable across Windows, macOS, and Linux)
API_KEY = os.getenv("WORKER_API_KEY", "")
MAX_CONTAINERS = max(0, int(os.getenv("TINYBOX_MAX_CONTAINERS", "0")))
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

DATA_DIR = Path(
    os.getenv("TINYBOX_DATA_DIR", str(Path(__file__).resolve().parent.parent / "data"))
)
DATA_DIR.mkdir(parents=True, exist_ok=True)
init_host_state(DATA_DIR)
VOLUMES_ROOT = DATA_DIR / "volumes"
VOLUMES_ROOT.mkdir(parents=True, exist_ok=True)
EXPIRATIONS_FILE = DATA_DIR / "expirations.json"
CRON_LOCK = threading.Lock()
MAX_VOLUME_BYTES = int(os.getenv("TINYBOX_MAX_VOLUME_MB", "512")) * 1024 * 1024
MAX_FILE_BYTES = 1 * 1024 * 1024  # 1 MB per text file read/write cap


def _read_ledger_unlocked() -> Dict[str, str]:
    if not EXPIRATIONS_FILE.exists():
        return {}
    try:
        return json.loads(EXPIRATIONS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_ledger_unlocked(ledger: Dict[str, str]) -> None:
    EXPIRATIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = EXPIRATIONS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
    os.replace(tmp, EXPIRATIONS_FILE)


def get_all_expirations() -> Dict[str, str]:
    with CRON_LOCK:
        return _read_ledger_unlocked()


def _parse_iso_utc(expires_at: Optional[str], default_hours: int = 6) -> datetime.datetime:
    if expires_at:
        try:
            dt = datetime.datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt.astimezone(datetime.timezone.utc)
        except Exception:
            pass
    return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=default_hours)


def schedule_expiry_cron(container_id: str, expires_at: Optional[str] = None) -> str:
    """Cross-platform expiry scheduling persisted atomically in expirations.json."""
    dt_utc = _parse_iso_utc(expires_at, default_hours=6)
    iso_str = dt_utc.isoformat().replace("+00:00", "Z")
    with CRON_LOCK:
        ledger = _read_ledger_unlocked()
        ledger[container_id] = iso_str
        _write_ledger_unlocked(ledger)
    return iso_str


def remove_expiry_cron(container_id: str, clear_ledger: bool = False) -> None:
    """Removes a container entry from expirations.json when requested."""
    if not clear_ledger:
        return
    with CRON_LOCK:
        ledger = _read_ledger_unlocked()
        if container_id in ledger:
            ledger.pop(container_id, None)
            _write_ledger_unlocked(ledger)


def migrate_expiry_cron(old_id: str, new_id: str, is_running: bool) -> Optional[str]:
    """Migrates persisted expires_at when a container is recreated."""
    with CRON_LOCK:
        ledger = _read_ledger_unlocked()
        existing = ledger.pop(old_id, None)
        if existing:
            ledger[new_id] = existing
            _write_ledger_unlocked(ledger)
            return existing
        _write_ledger_unlocked(ledger)
    return None


def _reap_expired_containers_sync() -> None:
    """Stops any running managed container whose expires_at in expirations.json has passed."""
    now = datetime.datetime.now(datetime.timezone.utc)
    ledger = get_all_expirations()
    if not ledger:
        return
    for cid, iso_val in list(ledger.items()):
        try:
            exp = _parse_iso_utc(iso_val, default_hours=0)
            if exp <= now:
                c = client.containers.get(cid)
                if c.labels.get("managed-by") == "vps-worker" and c.status == "running":
                    c.stop(timeout=5)
        except NotFound:
            remove_expiry_cron(cid, clear_ledger=True)
        except Exception:
            pass


async def _expiry_watchdog_loop() -> None:
    while True:
        await asyncio.to_thread(_reap_expired_containers_sync)
        await asyncio.sleep(30)


def _is_short_job_busy() -> bool:
    return bool(active_tasks) or gpu_lock.locked()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    expiry_task = asyncio.create_task(_expiry_watchdog_loop())
    update_task = asyncio.create_task(periodic_update_loop(_is_short_job_busy))
    try:
        yield
    finally:
        expiry_task.cancel()
        update_task.cancel()


app = FastAPI(title="TinyBox Framework", version="2.0.0", lifespan=lifespan)
app.add_middleware(TinyBoxHostLockMiddleware)


def verify_api_key(key: Optional[str] = Security(api_key_header)) -> str:
    if not API_KEY:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="WORKER_API_KEY is not configured on the worker node.",
        )
    if not key or not secrets.compare_digest(key, API_KEY):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-API-Key header.",
        )
    return key


def verify_terminal_ticket(token: str, expected_container_id: str) -> bool:
    """Verifies a short-lived HMAC-SHA256 terminal ticket minted by Next.js."""
    if not API_KEY or not token or "." not in token:
        return False
    try:
        encoded, sig = token.split(".", 1)
        expected_sig = base64.urlsafe_b64encode(
            hmac.new(API_KEY.encode("utf-8"), encoded.encode("utf-8"), hashlib.sha256).digest()
        ).decode("ascii").rstrip("=")
        if not secrets.compare_digest(sig, expected_sig):
            return False
        padded = encoded + "=" * (-len(encoded) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        cid = str(payload.get("cid", ""))
        exp = int(payload.get("exp", 0))
        if exp < int(time.time() * 1000):
            return False
        return cid == expected_container_id
    except Exception:
        return False


# Connect to the local Docker daemon
try:
    client = docker.from_env()
except Exception as exc:
    raise RuntimeError(f"Failed to connect to Docker daemon: {exc}")

# Hard resource caps per container (safe for i3-6006U / 4 GB RAM)
DEFAULT_MEM_LIMIT = "512m"
DEFAULT_CPU_QUOTA = 50000    # 50,000 / 100,000 = 0.5 vCPU
DEFAULT_CPU_PERIOD = 100000
DEFAULT_PIDS_LIMIT = 100

ALLOWED_IMAGES = {
    "python:3.12-alpine",
    "node:20-alpine",
    "alpine:latest",
}


def get_managed_container(container_id: str):
    try:
        container = client.containers.get(container_id)
    except NotFound:
        raise HTTPException(status_code=404, detail="Container not found.")
    if container.labels.get("managed-by") != "vps-worker":
        raise HTTPException(status_code=403, detail="Container is not managed by vps-worker.")
    return container


def get_volume_dir(container_name: str, create: bool = False) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", container_name)
    vol = (VOLUMES_ROOT / safe).resolve()
    if VOLUMES_ROOT.resolve() not in vol.parents:
        raise HTTPException(status_code=400, detail="Invalid container volume path.")
    if create:
        vol.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(vol, 0o777)
        except OSError:
            pass
        readme = vol / "README.txt"
        if not any(vol.iterdir()):
            readme.write_text(
                "Welcome to your TinyBox /app workspace!\n"
                "Files stored here persist across container restarts.\n",
                encoding="utf-8",
            )
    return vol


def resolve_jailed_path(vol_root: Path, rel_path: str) -> Path:
    cleaned = (rel_path or "").lstrip("/")
    target = (vol_root / cleaned).resolve()
    root_resolved = vol_root.resolve()
    if target != root_resolved and root_resolved not in target.parents:
        raise HTTPException(status_code=400, detail="Path escapes /app workspace.")
    return target


def get_dir_size(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for root, _, files in os.walk(path):
        for fname in files:
            fpath = os.path.join(root, fname)
            try:
                if not os.path.islink(fpath):
                    total += os.path.getsize(fpath)
            except OSError:
                pass
    return total


class ContainerCreateRequest(BaseModel):
    name: str = Field(..., pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{2,40}$")
    image: str = "python:3.12-alpine"
    command: Optional[List[str]] = None
    env: Optional[Dict[str, str]] = None
    mem_limit: str = Field(default=DEFAULT_MEM_LIMIT, pattern=r"^(128|256|512)m$")
    expires_at: Optional[str] = None


class ExpiryUpdateRequest(BaseModel):
    expires_at: Optional[str] = None
    add_hours: Optional[int] = Field(default=None, ge=1, le=24)


class FileWriteRequest(BaseModel):
    path: str = Field(..., min_length=1, max_length=255)
    content: str = ""


class MkdirRequest(BaseModel):
    path: str = Field(..., min_length=1, max_length=255)


class RenameRequest(BaseModel):
    old_path: str = Field(..., min_length=1, max_length=255)
    new_path: str = Field(..., min_length=1, max_length=255)


class ExecRequest(BaseModel):
    command: str = Field(..., min_length=1, max_length=1000)


class GitCloneRequest(BaseModel):
    repo_url: str = Field(..., min_length=10, max_length=300)
    branch: Optional[str] = Field(default=None, max_length=80)


class ContainerConfigUpdateRequest(BaseModel):
    command: Optional[List[str]] = None
    env: Optional[Dict[str, str]] = None
    mem_limit: Optional[str] = Field(default=None, pattern=r"^(128|256|512)m$")


class DeployRequest(BaseModel):
    repo_url: str = Field(..., min_length=5, max_length=500)
    branch: str = Field(default="main", max_length=120)
    access_token: Optional[str] = Field(default=None, max_length=1000)
    should_start: bool = True
    env_overrides: Optional[Dict[str, str]] = None


def _count_running_managed() -> int:
    try:
        return len(
            client.containers.list(
                filters={"label": "managed-by=vps-worker", "status": "running"}
            )
        )
    except Exception:
        return 0


def _force_stop_all_managed() -> int:
    stopped = 0
    try:
        for c in client.containers.list(filters={"label": "managed-by=vps-worker"}):
            try:
                c.stop(timeout=3)
                stopped += 1
            except Exception:
                pass
    except Exception:
        pass
    return stopped


@app.get("/health")
def health_check():
    """Unauthenticated health endpoint for Cloudflare/uptime checks."""
    can_accept, pause_reason = check_can_accept_workload()
    return {
        "status": "ok",
        "node": NODE_NAME,
        "node_tier": NODE_TIER,
        "expected_hostname": EXPECTED_HOSTNAME,
        "control_plane": CONTROL_PLANE_URL,
        "max_containers": MAX_CONTAINERS or None,
        "paused": is_paused(),
        "accepting_workloads": can_accept,
        "pause_reason": pause_reason,
        **get_host_metrics(),
        **get_gpu_health_fields(),
        **get_updater_health_fields(),
    }


app.include_router(create_easter_egg_router())
app.include_router(
    create_updater_router(
        verify_api_key=verify_api_key,
        is_busy_fn=_is_short_job_busy,
    )
)


app.include_router(
    create_local_control_router(
        get_container_count=_count_running_managed,
        force_stop_all_fn=_force_stop_all_managed,
    )
)


app.include_router(
    create_gpu_router(
        docker_client=client,
        verify_api_key=verify_api_key,
        data_dir=DATA_DIR,
        node_name=NODE_NAME,
        control_plane_url=CONTROL_PLANE_URL,
        api_key=API_KEY,
    )
)
app.include_router(
    create_ephemeral_tasks_router(
        docker_client=client,
        verify_api_key=verify_api_key,
        data_dir=DATA_DIR,
        node_name=NODE_NAME,
        control_plane_url=CONTROL_PLANE_URL,
        api_key=API_KEY,
    )
)


@app.get("/containers", dependencies=[Depends(verify_api_key)])
def list_containers():
    """List all containers managed by this worker."""
    containers = client.containers.list(all=True, filters={"label": "managed-by=vps-worker"})
    expirations = get_all_expirations()
    return [
        {
            "id": c.short_id,
            "name": c.name,
            "status": c.status,
            "image": c.image.tags[0] if c.image.tags else "unknown",
            "expires_at": expirations.get(c.short_id),
        }
        for c in containers
    ]


@app.post("/containers/create", dependencies=[Depends(verify_api_key)], status_code=201)
def create_container(req: ContainerCreateRequest):
    """Create and start a resource-capped micro-VPS container with persistent /app volume."""
    req_mem_mb = int(req.mem_limit.rstrip("m"))
    can_accept, deny_reason = check_can_accept_workload(requested_mem_mb=req_mem_mb)
    if not can_accept:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=deny_reason,
        )

    if req.image not in ALLOWED_IMAGES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Image not allowed. Choose from: {sorted(ALLOWED_IMAGES)}",
        )

    if MAX_CONTAINERS > 0:
        existing = client.containers.list(
            all=True, filters={"label": "managed-by=vps-worker"}
        )
        if len(existing) >= MAX_CONTAINERS:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Node at donor capacity ({len(existing)}/{MAX_CONTAINERS} containers).",
            )

    vol_dir = get_volume_dir(req.name, create=True)

    try:
        container = client.containers.run(
            image=req.image,
            name=req.name,
            command=req.command or ["sh", "-c", "sleep infinity"],
            environment=req.env or {},
            working_dir="/app",
            volumes={str(vol_dir): {"bind": "/app", "mode": "rw"}},
            detach=True,
            mem_limit=req.mem_limit,
            memswap_limit=req.mem_limit,
            cpu_period=DEFAULT_CPU_PERIOD,
            cpu_quota=DEFAULT_CPU_QUOTA,
            pids_limit=DEFAULT_PIDS_LIMIT,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            restart_policy={"Name": "no"},
            labels={
                "managed-by": "vps-worker",
                "tinybox.mem_limit": req.mem_limit,
            },
        )
        expires_iso = schedule_expiry_cron(container.short_id, req.expires_at)
        return {
            "id": container.short_id,
            "name": container.name,
            "status": container.status,
            "mem_limit": req.mem_limit,
            "vcpu": 0.5,
            "expires_at": expires_iso,
        }
    except APIError as exc:
        raise HTTPException(status_code=400, detail=str(exc.explanation or exc))



@app.post("/containers/{container_id}/start", dependencies=[Depends(verify_api_key)])
def start_container(container_id: str, req: Optional[ExpiryUpdateRequest] = None):
    container = get_managed_container(container_id)
    try:
        container.start()
        existing = get_all_expirations().get(container.short_id)
        desired = req.expires_at if (req and req.expires_at) else existing
        if desired:
            dt = _parse_iso_utc(desired)
            if dt <= datetime.datetime.now(datetime.timezone.utc):
                desired = None
        expires_iso = schedule_expiry_cron(container.short_id, desired)
        return {"id": container.short_id, "status": "running", "expires_at": expires_iso}
    except APIError as exc:
        raise HTTPException(status_code=400, detail=str(exc.explanation or exc))


@app.post("/containers/{container_id}/stop", dependencies=[Depends(verify_api_key)])
def stop_container(container_id: str):
    container = get_managed_container(container_id)
    try:
        container.stop(timeout=5)
        remove_expiry_cron(container.short_id, clear_ledger=False)
        return {"id": container.short_id, "status": "exited"}
    except APIError as exc:
        raise HTTPException(status_code=400, detail=str(exc.explanation or exc))


@app.post("/containers/{container_id}/renew", dependencies=[Depends(verify_api_key)])
def renew_container(container_id: str, req: ExpiryUpdateRequest):
    """Updates expires_at in ledger and reschedules the container's OS crontab stop job."""
    container = get_managed_container(container_id)
    container.reload()
    now_utc = datetime.datetime.now(datetime.timezone.utc)

    if req.expires_at:
        next_iso = req.expires_at
    else:
        add_h = req.add_hours or 6
        existing = get_all_expirations().get(container.short_id)
        base = max(now_utc, _parse_iso_utc(existing)) if existing else now_utc
        max_dt = now_utc + datetime.timedelta(hours=24)
        next_dt = min(base + datetime.timedelta(hours=add_h), max_dt)
        next_iso = next_dt.isoformat().replace("+00:00", "Z")

    scheduled_iso = schedule_expiry_cron(container.short_id, next_iso)
    return {
        "id": container.short_id,
        "status": container.status,
        "expires_at": scheduled_iso,
    }



@app.post("/containers/{container_id}/restart", dependencies=[Depends(verify_api_key)])
def restart_container(container_id: str):
    container = get_managed_container(container_id)
    try:
        container.restart(timeout=5)
        return {"id": container.short_id, "status": "running"}
    except APIError as exc:
        raise HTTPException(status_code=400, detail=str(exc.explanation or exc))



def _wipe_volume_dir(vol_root: Path, remove_root: bool = False) -> None:
    """
    Completely removes all contents of a container volume directory (including
    root-owned files created by processes inside the container) and optionally
    removes the directory itself.
    """
    if not vol_root.exists():
        return

    # 1. Fast path: host-side removal
    for child in list(vol_root.iterdir()):
        try:
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
        except OSError:
            pass

    # 2. Fallback for root-owned files created inside containers (e.g. .packages)
    if any(vol_root.iterdir()):
        try:
            client.containers.run(
                image="alpine:latest",
                command=["sh", "-c", "rm -rf /target/* /target/.[!.]* /target/..?*"],
                volumes={str(vol_root): {"bind": "/target", "mode": "rw"}},
                remove=True,
                network_mode="none",
                mem_limit="64m",
                pids_limit=32,
            )
        except Exception:
            pass

    if remove_root:
        try:
            shutil.rmtree(vol_root, ignore_errors=True)
            if vol_root.exists():
                vol_root.rmdir()
        except OSError:
            pass


@app.delete("/containers/{container_id}", dependencies=[Depends(verify_api_key)])
def delete_container(container_id: str):
    container = get_managed_container(container_id)
    cname = container.name
    cid = container.short_id
    try:
        container.remove(force=True)
        remove_expiry_cron(cid, clear_ledger=True)
        vol_dir = get_volume_dir(cname, create=False)
        _wipe_volume_dir(vol_dir, remove_root=True)
        return {"id": container_id, "deleted": True}
    except APIError as exc:
        raise HTTPException(status_code=400, detail=str(exc.explanation or exc))



@app.get("/containers/{container_id}/logs", dependencies=[Depends(verify_api_key)])
def get_container_logs(container_id: str, tail: int = 100):
    container = get_managed_container(container_id)
    logs = container.logs(tail=min(max(tail, 1), 500)).decode("utf-8", errors="replace")
    return {"id": container.short_id, "logs": logs}


@app.get("/containers/{container_id}/stats", dependencies=[Depends(verify_api_key)])
def get_container_stats(container_id: str):
    container = get_managed_container(container_id)
    container.reload()
    if container.status != "running":
        return {
            "id": container.short_id,
            "status": container.status,
            "cpu_percent": 0.0,
            "mem_usage_mb": 0.0,
            "mem_limit_mb": 0.0,
            "pids": 0,
            "net_rx_bytes": 0,
            "net_tx_bytes": 0,
            "disk_usage_mb": round(get_dir_size(get_volume_dir(container.name)) / (1024 * 1024), 2),
        }

    stats: Dict[str, Any] = container.stats(stream=False)
    cpu_delta = (
        stats.get("cpu_stats", {}).get("cpu_usage", {}).get("total_usage", 0)
        - stats.get("precpu_stats", {}).get("cpu_usage", {}).get("total_usage", 0)
    )
    sys_delta = (
        stats.get("cpu_stats", {}).get("system_cpu_usage", 0)
        - stats.get("precpu_stats", {}).get("system_cpu_usage", 0)
    )
    online_cpus = stats.get("cpu_stats", {}).get("online_cpus") or len(
        stats.get("cpu_stats", {}).get("cpu_usage", {}).get("percpu_usage") or [1]
    )
    cpu_pct = (cpu_delta / sys_delta) * online_cpus * 100.0 if sys_delta > 0 and cpu_delta > 0 else 0.0

    mem_stats = stats.get("memory_stats", {})
    mem_usage = mem_stats.get("usage", 0)
    mem_limit = mem_stats.get("limit", 0)
    pids = stats.get("pids_stats", {}).get("current", 0)

    net_rx = 0
    net_tx = 0
    for iface in (stats.get("networks") or {}).values():
        net_rx += iface.get("rx_bytes", 0)
        net_tx += iface.get("tx_bytes", 0)

    return {
        "id": container.short_id,
        "status": container.status,
        "cpu_percent": round(cpu_pct, 2),
        "mem_usage_mb": round(mem_usage / (1024 * 1024), 2),
        "mem_limit_mb": round(mem_limit / (1024 * 1024), 2),
        "pids": pids,
        "net_rx_bytes": net_rx,
        "net_tx_bytes": net_tx,
        "disk_usage_mb": round(get_dir_size(get_volume_dir(container.name)) / (1024 * 1024), 2),
    }


@app.post("/containers/{container_id}/exec", dependencies=[Depends(verify_api_key)])
def exec_in_container(container_id: str, req: ExecRequest):
    container = get_managed_container(container_id)
    container.reload()
    if container.status != "running":
        raise HTTPException(status_code=409, detail="Container must be running to exec commands.")
    res = container.exec_run(["sh", "-c", req.command], workdir="/app", demux=False)
    output = res.output.decode("utf-8", errors="replace") if res.output else ""
    return {"id": container.short_id, "exit_code": res.exit_code, "output": output}


# ------------------------------------------------------------------------------
# Web File Manager (jailed to DATA_DIR/volumes/<container_name>)
# ------------------------------------------------------------------------------
@app.get("/containers/{container_id}/files", dependencies=[Depends(verify_api_key)])
def list_files(container_id: str, path: str = Query(default="")):
    container = get_managed_container(container_id)
    vol_root = get_volume_dir(container.name, create=True)
    target = resolve_jailed_path(vol_root, path)
    if not target.exists() or not target.is_dir():
        raise HTTPException(status_code=404, detail="Directory not found.")

    entries = []
    for entry in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        try:
            st = entry.stat()
            rel = str(entry.relative_to(vol_root)).replace("\\", "/")
            entries.append(
                {
                    "name": entry.name,
                    "path": rel,
                    "type": "dir" if entry.is_dir() else "file",
                    "size": 0 if entry.is_dir() else st.st_size,
                    "mtime": int(st.st_mtime * 1000),
                }
            )
        except OSError:
            continue

    return {
        "path": str(target.relative_to(vol_root)).replace("\\", "/") if target != vol_root else "",
        "disk_usage_mb": round(get_dir_size(vol_root) / (1024 * 1024), 2),
        "disk_limit_mb": MAX_VOLUME_BYTES // (1024 * 1024),
        "entries": entries,
    }


@app.get("/containers/{container_id}/files/content", dependencies=[Depends(verify_api_key)])
def read_file_content(container_id: str, path: str = Query(...)):
    container = get_managed_container(container_id)
    vol_root = get_volume_dir(container.name, create=True)
    target = resolve_jailed_path(vol_root, path)
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found.")
    if target.stat().st_size > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 1 MB editor limit.")
    content = target.read_text(encoding="utf-8", errors="replace")
    return {"path": path.lstrip("/"), "content": content, "size": target.stat().st_size}


@app.put("/containers/{container_id}/files/content", dependencies=[Depends(verify_api_key)])
def write_file_content(container_id: str, req: FileWriteRequest):
    container = get_managed_container(container_id)
    vol_root = get_volume_dir(container.name, create=True)
    target = resolve_jailed_path(vol_root, req.path)
    data = req.content.encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 1 MB limit.")
    existing_size = target.stat().st_size if target.exists() and target.is_file() else 0
    if get_dir_size(vol_root) - existing_size + len(data) > MAX_VOLUME_BYTES:
        raise HTTPException(status_code=413, detail="Workspace exceeds 512 MB disk quota.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return {"ok": True, "path": req.path.lstrip("/"), "size": len(data)}


@app.post("/containers/{container_id}/files/mkdir", dependencies=[Depends(verify_api_key)])
def make_directory(container_id: str, req: MkdirRequest):
    container = get_managed_container(container_id)
    vol_root = get_volume_dir(container.name, create=True)
    target = resolve_jailed_path(vol_root, req.path)
    target.mkdir(parents=True, exist_ok=True)
    return {"ok": True, "path": req.path.lstrip("/")}


@app.delete("/containers/{container_id}/files", dependencies=[Depends(verify_api_key)])
def delete_file(container_id: str, path: str = Query(...)):
    container = get_managed_container(container_id)
    vol_root = get_volume_dir(container.name, create=True)
    target = resolve_jailed_path(vol_root, path)
    if target == vol_root:
        raise HTTPException(status_code=400, detail="Cannot delete /app root.")
    if not target.exists():
        raise HTTPException(status_code=404, detail="Path not found.")
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    return {"ok": True, "deleted": path.lstrip("/")}


@app.post("/containers/{container_id}/files/rename", dependencies=[Depends(verify_api_key)])
def rename_file(container_id: str, req: RenameRequest):
    container = get_managed_container(container_id)
    vol_root = get_volume_dir(container.name, create=True)
    src = resolve_jailed_path(vol_root, req.old_path)
    dst = resolve_jailed_path(vol_root, req.new_path)
    if src == vol_root or dst == vol_root:
        raise HTTPException(status_code=400, detail="Cannot rename /app root.")
    if not src.exists():
        raise HTTPException(status_code=404, detail="Source path not found.")
    if dst.exists():
        raise HTTPException(status_code=409, detail="Destination already exists.")
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    return {"ok": True, "old_path": req.old_path.lstrip("/"), "new_path": req.new_path.lstrip("/")}


SKIP_SEARCH_DIRS = {".git", "node_modules", "__pycache__", "venv", ".venv", "dist", ".next"}


@app.get("/containers/{container_id}/files/search", dependencies=[Depends(verify_api_key)])
def search_files(container_id: str, q: str = Query(..., min_length=1, max_length=120)):
    container = get_managed_container(container_id)
    vol_root = get_volume_dir(container.name, create=True)
    needle = q.lower()
    matches = []

    for root, dirs, files in os.walk(vol_root):
        dirs[:] = [d for d in dirs if d not in SKIP_SEARCH_DIRS]
        for fname in files:
            fpath = Path(root) / fname
            try:
                if fpath.is_symlink() or fpath.stat().st_size > 512 * 1024:
                    continue
                text = fpath.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            rel = str(fpath.relative_to(vol_root)).replace("\\", "/")
            for line_no, line in enumerate(text.splitlines(), start=1):
                if needle in line.lower():
                    matches.append(
                        {
                            "path": rel,
                            "line": line_no,
                            "preview": line.strip()[:160],
                        }
                    )
                    if len(matches) >= 100:
                        return {"query": q, "matches": matches, "truncated": True}

    return {"query": q, "matches": matches, "truncated": False}


# ------------------------------------------------------------------------------
# One-Click Git Clone & Config Update (preserving persistent /app volume)
# ------------------------------------------------------------------------------
@app.post("/containers/{container_id}/git-clone", dependencies=[Depends(verify_api_key)])
def git_clone_into_workspace(container_id: str, req: GitCloneRequest):
    container = get_managed_container(container_id)
    if not re.match(r"^https://[a-zA-Z0-9._\-/:@]+$", req.repo_url):
        raise HTTPException(status_code=400, detail="Only valid https:// Git URLs are allowed.")
    if req.branch and not re.match(r"^[a-zA-Z0-9._\-/]+$", req.branch):
        raise HTTPException(status_code=400, detail="Invalid branch name.")

    vol_root = get_volume_dir(container.name, create=True)
    # Clear existing files in /app before cloning fresh repo
    for child in list(vol_root.iterdir()):
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)

    cmd = ["git", "clone", "--depth", "1"]
    if req.branch:
        cmd.extend(["--branch", req.branch])
    cmd.extend([req.repo_url, str(vol_root)])

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=60,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_TERMINAL_PROMPT": "0"},
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="Git clone timed out after 60s.")

    if proc.returncode != 0:
        raise HTTPException(
            status_code=400,
            detail=(proc.stderr or proc.stdout or "git clone failed").strip()[:400],
        )

    size = get_dir_size(vol_root)
    if size > MAX_VOLUME_BYTES:
        for child in list(vol_root.iterdir()):
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
        raise HTTPException(status_code=413, detail="Cloned repository exceeds 512 MB disk quota.")

    return {
        "ok": True,
        "repo_url": req.repo_url,
        "disk_usage_mb": round(size / (1024 * 1024), 2),
    }


@app.put("/containers/{container_id}/config", dependencies=[Depends(verify_api_key)])
def update_container_config(container_id: str, req: ContainerConfigUpdateRequest):
    """Recreates container with new command/env/mem_limit while preserving its /app volume."""
    old = get_managed_container(container_id)
    cname = old.name
    image_tag = old.image.tags[0] if old.image.tags else "alpine:latest"
    if image_tag not in ALLOWED_IMAGES:
        image_tag = "alpine:latest"

    old_cfg = old.attrs.get("Config", {})
    old_cmd = old_cfg.get("Cmd") or ["sh", "-c", "sleep infinity"]
    old_env_list = old_cfg.get("Env") or []
    old_env: Dict[str, str] = {}
    for entry in old_env_list:
        if "=" in entry:
            k, v = entry.split("=", 1)
            if k not in {"PATH", "HOSTNAME", "HOME", "NODE_VERSION", "YARN_VERSION", "PYTHON_VERSION"}:
                old_env[k] = v

    new_mem = req.mem_limit or old.labels.get("tinybox.mem_limit") or DEFAULT_MEM_LIMIT
    new_cmd = req.command if req.command is not None else old_cmd
    new_env = req.env if req.env is not None else old_env
    vol_dir = get_volume_dir(cname, create=True)

    try:
        old_id = old.short_id
        old.remove(force=True)
        new_c = client.containers.run(
            image=image_tag,
            name=cname,
            command=new_cmd,
            environment=new_env,
            working_dir="/app",
            volumes={str(vol_dir): {"bind": "/app", "mode": "rw"}},
            detach=True,
            mem_limit=new_mem,
            memswap_limit=new_mem,
            cpu_period=DEFAULT_CPU_PERIOD,
            cpu_quota=DEFAULT_CPU_QUOTA,
            pids_limit=DEFAULT_PIDS_LIMIT,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            restart_policy={"Name": "no"},
            labels={
                "managed-by": "vps-worker",
                "tinybox.mem_limit": new_mem,
            },
        )
        migrate_expiry_cron(old_id, new_c.short_id, is_running=True)
        return {
            "id": new_c.short_id,
            "name": new_c.name,
            "status": new_c.status,
            "mem_limit": new_mem,
            "vcpu": 0.5,
        }
    except APIError as exc:
        raise HTTPException(status_code=400, detail=str(exc.explanation or exc))


def sanitize_logs(text: str, token: Optional[str]) -> str:
    if not token:
        return text
    return text.replace(token, "***")


@app.post("/containers/{container_id}/deploy", dependencies=[Depends(verify_api_key)])
def deploy_container(container_id: str, req: DeployRequest):
    """
    Vercel-style deploy pipeline:
    1. Shallow-clone public or private GitHub repo into persistent /app volume (stripping token from .git/config).
    2. Parse & validate optional /app/tinybox.json.
    3. Run installCommand & buildCommand inside an ephemeral sandboxed Docker build container.
    4. Recreate runtime container with startCommand, runtime, memory, and merged env vars.
    5. Start runtime container ONLY if should_start=True (respecting +6h TTL).
    """
    t0 = time.time()
    old = get_managed_container(container_id)
    cname = old.name
    old_image = old.image.tags[0] if old.image.tags else "node:20-alpine"
    old_mem = old.labels.get("tinybox.mem_limit") or DEFAULT_MEM_LIMIT
    old_cfg = old.attrs.get("Config", {})
    old_cmd = old_cfg.get("Cmd") or ["sh", "-c", "sleep infinity"]

    if not re.match(r"^https://[a-zA-Z0-9._\-/:@]+$", req.repo_url):
        raise HTTPException(status_code=400, detail="Only valid https:// Git URLs are allowed.")
    if not re.match(r"^[a-zA-Z0-9._\-/]+$", req.branch):
        raise HTTPException(status_code=400, detail="Invalid branch name.")

    log_lines: List[str] = [f"[tinybox] Starting deploy for {cname} ({req.branch})"]
    vol_root = get_volume_dir(cname, create=True)

    # Clear existing /app contents (including root-owned files) before fresh shallow clone
    _wipe_volume_dir(vol_root, remove_root=False)

    clone_url = req.repo_url
    if req.access_token and req.repo_url.startswith("https://"):
        clone_url = f"https://x-access-token:{req.access_token}@{req.repo_url[len('https://'):]}"

    cmd = ["git", "clone", "--depth", "1", "--branch", req.branch, clone_url, str(vol_root)]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=60,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_TERMINAL_PROMPT": "0"},
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "id": old.short_id,
            "status": old.status,
            "mem_limit": old_mem,
            "config": {},
            "build_logs": "\n".join(log_lines + ["[error] git clone timed out after 60s"]),
            "duration_ms": int((time.time() - t0) * 1000),
        }

    # Immediately strip token from cloned repo's .git/config (never walk up to framework .git)
    if (vol_root / ".git").exists():
        try:
            subprocess.run(
                ["git", "-C", str(vol_root), "remote", "set-url", "origin", req.repo_url],
                capture_output=True,
                timeout=10,
                env={
                    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                    "GIT_CEILING_DIRECTORIES": str(vol_root.parent),
                },
            )
        except Exception:
            pass

    if proc.returncode != 0:
        err_out = sanitize_logs((proc.stderr or proc.stdout or "git clone failed").strip(), req.access_token)
        log_lines.append(f"[error] git clone failed:\n{err_out[:1200]}")
        return {
            "ok": False,
            "id": old.short_id,
            "status": old.status,
            "mem_limit": old_mem,
            "config": {},
            "build_logs": "\n".join(log_lines),
            "duration_ms": int((time.time() - t0) * 1000),
        }

    if get_dir_size(vol_root) > MAX_VOLUME_BYTES:
        for child in list(vol_root.iterdir()):
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
        log_lines.append("[error] Cloned repository exceeds 512 MB disk quota.")
        return {
            "ok": False,
            "id": old.short_id,
            "status": old.status,
            "mem_limit": old_mem,
            "config": {},
            "build_logs": "\n".join(log_lines),
            "duration_ms": int((time.time() - t0) * 1000),
        }

    log_lines.append(f"[tinybox] Cloned {req.repo_url}@{req.branch}")

    # Ensure unprivileged cap_drop=["ALL"] build/runtime containers can write inside /app
    try:
        os.chmod(vol_root, 0o777)
        for r, dirs, files in os.walk(vol_root):
            for d in dirs:
                try:
                    os.chmod(os.path.join(r, d), 0o777)
                except OSError:
                    pass
            for f in files:
                try:
                    os.chmod(os.path.join(r, f), 0o666)
                except OSError:
                    pass
    except OSError:
        pass

    # Parse optional tinybox.json
    tb_config: Dict[str, Any] = {}
    cfg_file = vol_root / "tinybox.json"
    if cfg_file.exists() and cfg_file.is_file():
        try:
            tb_config = json.loads(cfg_file.read_text(encoding="utf-8"))
            log_lines.append("[tinybox] Loaded tinybox.json")
        except Exception as exc:
            log_lines.append(f"[error] Invalid tinybox.json: {exc}")
            return {
                "ok": False,
                "id": old.short_id,
                "status": old.status,
                "mem_limit": old_mem,
                "config": {},
                "build_logs": "\n".join(log_lines),
                "duration_ms": int((time.time() - t0) * 1000),
            }

    runtime_image = str(tb_config.get("runtime") or old_image)
    if runtime_image not in ALLOWED_IMAGES:
        log_lines.append(f"[error] Unsupported runtime '{runtime_image}' in tinybox.json. Allowed: {sorted(ALLOWED_IMAGES)}")
        return {
            "ok": False,
            "id": old.short_id,
            "status": old.status,
            "mem_limit": old_mem,
            "config": tb_config,
            "build_logs": "\n".join(log_lines),
            "duration_ms": int((time.time() - t0) * 1000),
        }

    mem_limit = str(tb_config.get("memory") or old_mem)
    if not re.match(r"^(128|256|512)m$", mem_limit):
        mem_limit = old_mem

    root_dir_rel = str(tb_config.get("rootDir") or ".").strip().lstrip("/")
    resolved_root = resolve_jailed_path(vol_root, "" if root_dir_rel in ("", ".") else root_dir_rel)
    container_workdir = "/app" if resolved_root == vol_root else f"/app/{resolved_root.relative_to(vol_root).as_posix()}"

    # Merge env: tinybox.json defaults < Neon secrets (env_overrides)
    merged_env: Dict[str, str] = {}
    if isinstance(tb_config.get("env"), dict):
        for k, v in tb_config["env"].items():
            merged_env[str(k)] = str(v)
    if req.env_overrides:
        for k, v in req.env_overrides.items():
            merged_env[str(k)] = str(v)

    # Run installCommand & buildCommand inside an ephemeral sandboxed Docker build container
    build_steps = []
    if tb_config.get("installCommand"):
        build_steps.append(("install", str(tb_config["installCommand"])))
    if tb_config.get("buildCommand"):
        build_steps.append(("build", str(tb_config["buildCommand"])))

    for step_name, step_cmd in build_steps:
        log_lines.append(f"[{step_name}] $ {step_cmd}")
        builder = None
        try:
            builder = client.containers.run(
                image=runtime_image,
                command=["sh", "-c", step_cmd],
                environment=merged_env,
                working_dir=container_workdir,
                volumes={str(vol_root): {"bind": "/app", "mode": "rw"}},
                detach=True,
                mem_limit=mem_limit,
                memswap_limit=mem_limit,
                cpu_period=DEFAULT_CPU_PERIOD,
                cpu_quota=DEFAULT_CPU_QUOTA,
                pids_limit=DEFAULT_PIDS_LIMIT,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                labels={"managed-by": "vps-worker-builder"},
            )
            result = builder.wait(timeout=120)
            step_out = builder.logs(stdout=True, stderr=True).decode("utf-8", errors="replace")
            if step_out.strip():
                log_lines.append(sanitize_logs(step_out.strip()[-4000:], req.access_token))
            exit_code = int(result.get("StatusCode", 1))
            if exit_code != 0:
                log_lines.append(f"[error] {step_name} exited with code {exit_code}")
                return {
                    "ok": False,
                    "id": old.short_id,
                    "status": old.status,
                    "mem_limit": mem_limit,
                    "config": tb_config,
                    "build_logs": "\n".join(log_lines),
                    "duration_ms": int((time.time() - t0) * 1000),
                }
        except Exception as exc:
            log_lines.append(f"[error] {step_name} failed: {sanitize_logs(str(exc), req.access_token)}")
            return {
                "ok": False,
                "id": old.short_id,
                "status": old.status,
                "mem_limit": mem_limit,
                "config": tb_config,
                "build_logs": "\n".join(log_lines),
                "duration_ms": int((time.time() - t0) * 1000),
            }
        finally:
            if builder is not None:
                try:
                    builder.remove(force=True)
                except Exception:
                    pass

    # Recreate runtime container with startCommand (start only if should_start=True)
    start_cmd_str = str(tb_config.get("startCommand") or "").strip()
    runtime_cmd = ["sh", "-c", start_cmd_str] if start_cmd_str else old_cmd

    try:
        old_id = old.short_id
        old.remove(force=True)
        new_c = client.containers.create(
            image=runtime_image,
            name=cname,
            command=runtime_cmd,
            environment=merged_env,
            working_dir=container_workdir,
            volumes={str(vol_root): {"bind": "/app", "mode": "rw"}},
            mem_limit=mem_limit,
            memswap_limit=mem_limit,
            cpu_period=DEFAULT_CPU_PERIOD,
            cpu_quota=DEFAULT_CPU_QUOTA,
            pids_limit=DEFAULT_PIDS_LIMIT,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            restart_policy={"Name": "no"},
            labels={
                "managed-by": "vps-worker",
                "tinybox.mem_limit": mem_limit,
            },
        )
        if req.should_start:
            new_c.start()
            new_c.reload()
            migrate_expiry_cron(old_id, new_c.short_id, is_running=True)
            log_lines.append("[tinybox] Deployment ready. Container started.")
        else:
            migrate_expiry_cron(old_id, new_c.short_id, is_running=False)
            log_lines.append("[tinybox] Build succeeded. Container left stopped (timer expired; renew +6h to start).")

        return {
            "ok": True,
            "id": new_c.short_id,
            "name": new_c.name,
            "status": new_c.status,
            "mem_limit": mem_limit,
            "vcpu": 0.5,
            "config": tb_config,
            "build_logs": "\n".join(log_lines),
            "duration_ms": int((time.time() - t0) * 1000),
        }
    except APIError as exc:
        log_lines.append(f"[error] Container recreate failed: {exc.explanation or exc}")
        return {
            "ok": False,
            "id": old.short_id,
            "status": "error",
            "mem_limit": mem_limit,
            "config": tb_config,
            "build_logs": "\n".join(log_lines),
            "duration_ms": int((time.time() - t0) * 1000),
        }


# ------------------------------------------------------------------------------
# Interactive PTY WebSocket Terminal (authenticated via 30s HMAC ticket)
# ------------------------------------------------------------------------------
@app.websocket("/ws/terminal/{container_id}")
async def container_terminal(websocket: WebSocket, container_id: str, token: str = Query(default="")):
    if not verify_terminal_ticket(token, container_id):
        await websocket.close(code=4401, reason="Invalid or expired terminal ticket")
        return

    try:
        container = get_managed_container(container_id)
        container.reload()
        if container.status != "running":
            await websocket.close(code=4409, reason="Container is not running")
            return
    except HTTPException as exc:
        await websocket.close(code=4404, reason=exc.detail)
        return

    await websocket.accept()

    exec_obj = client.api.exec_create(
        container.id,
        cmd=["/bin/sh"],
        stdin=True,
        tty=True,
        workdir="/app",
        environment={"TERM": "xterm-256color"},
    )
    exec_id = exec_obj["Id"]
    raw_sock = client.api.exec_start(exec_id, detach=False, tty=True, stream=False, socket=True)
    sock = getattr(raw_sock, "_sock", raw_sock)
    sock.setblocking(False)

    loop = asyncio.get_running_loop()
    closed = False

    async def docker_to_ws():
        nonlocal closed
        try:
            while not closed:
                data = await loop.sock_recv(sock, 4096)
                if not data:
                    break
                await websocket.send_text(data.decode("utf-8", errors="replace"))
        except Exception:
            pass
        finally:
            closed = True

    async def ws_to_docker():
        nonlocal closed
        try:
            while not closed:
                msg = await websocket.receive_text()
                if msg.startswith('{"type":"resize"'):
                    try:
                        parsed = json.loads(msg)
                        cols = int(parsed.get("cols", 80))
                        rows = int(parsed.get("rows", 24))
                        client.api.exec_resize(exec_id, height=max(rows, 5), width=max(cols, 20))
                        continue
                    except Exception:
                        pass
                await loop.sock_sendall(sock, msg.encode("utf-8"))
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            closed = True

    t1 = asyncio.create_task(docker_to_ws())
    t2 = asyncio.create_task(ws_to_docker())
    done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()
    try:
        sock.close()
    except Exception:
        pass
    try:
        await websocket.close()
    except Exception:
        pass
