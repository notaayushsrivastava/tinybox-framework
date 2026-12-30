import asyncio
import json
import os
import re
import shutil
import time
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

from docker.errors import APIError, NotFound
from docker.types import DeviceRequest
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from host_guard import check_can_accept_workload

GPU_ENABLED = os.getenv("TINYBOX_GPU_ENABLED", "false").lower() in ("1", "true", "yes")
GPU_MODEL = os.getenv("TINYBOX_GPU_MODEL", "GTX 1660 Ti")
GPU_VRAM_MB = int(os.getenv("TINYBOX_GPU_VRAM_MB", "6144"))
GPU_MAX_DURATION_SEC = min(300, max(30, int(os.getenv("TINYBOX_GPU_MAX_DURATION_SEC", "300"))))
GPU_OUTPUT_RETENTION_SEC = int(os.getenv("TINYBOX_GPU_OUTPUT_RETENTION_SEC", "1800"))  # 30 mins
GPU_OUTPUT_MAX_BYTES = int(os.getenv("TINYBOX_GPU_OUTPUT_MAX_MB", "256")) * 1024 * 1024

ALLOWED_GPU_IMAGES = {
    "tinybox-gpu-py312:latest",
    "nvidia/cuda:12.4.1-runtime-ubuntu22.04",
}

gpu_lock = asyncio.Lock()
active_gpu_lease: Optional[dict] = None
last_logs_cache: Dict[str, str] = {}


class GpuLeaseRequest(BaseModel):
    lease_id: str = Field(..., min_length=4, max_length=64)
    name: str = Field(..., pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{2,60}$")
    image: str = "tinybox-gpu-py312:latest"
    command: List[str]
    env: Optional[Dict[str, str]] = None
    duration_sec: int = Field(default=300, ge=30, le=300)


def _safe_lease_dir(output_root: Path, lease_id: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9_-]", "_", lease_id)
    target = (output_root / safe).resolve()
    if output_root.resolve() not in target.parents:
        raise HTTPException(status_code=400, detail="Invalid lease ID")
    return target


def _dir_size(path: Path) -> int:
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


def _enforce_output_cap(output_dir: Path) -> None:
    """Trims newest/largest files if /output exceeded the 256 MB cap."""
    if not output_dir.exists() or _dir_size(output_dir) <= GPU_OUTPUT_MAX_BYTES:
        return
    files: List[tuple[int, Path]] = []
    for root, _, fnames in os.walk(output_dir):
        for fname in fnames:
            p = Path(root) / fname
            try:
                if not p.is_symlink():
                    files.append((p.stat().st_size, p))
            except OSError:
                pass
    files.sort(key=lambda item: item[0], reverse=True)
    for _, p in files:
        if _dir_size(output_dir) <= GPU_OUTPUT_MAX_BYTES:
            break
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def _notify_control_plane_sync(
    control_plane_url: str,
    node_name: str,
    api_key: str,
    lease_id: str,
    docker_id: str,
    reason: str,
    logs_snapshot: str,
) -> None:
    if not control_plane_url or not api_key:
        return
    url = f"{control_plane_url.rstrip('/')}/api/gpu/webhook/slot-freed"
    payload = json.dumps(
        {
            "lease_id": lease_id,
            "docker_id": docker_id,
            "reason": reason,
            "logs_snapshot": logs_snapshot[-65536:],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Node-Id": node_name,
            "X-Worker-Key": api_key,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8):
            pass
    except Exception:
        # Control plane also has a fallback poll dispatcher on GET /api/gpu/status
        pass


def get_gpu_health_fields() -> dict:
    return {
        "gpu_enabled": GPU_ENABLED,
        "gpu_model": GPU_MODEL if GPU_ENABLED else None,
        "gpu_vram_mb": GPU_VRAM_MB if GPU_ENABLED else None,
        "gpu_available": (GPU_ENABLED and not gpu_lock.locked()),
    }


def create_gpu_router(
    docker_client,
    verify_api_key,
    data_dir: Path,
    node_name: str,
    control_plane_url: str,
    api_key: str,
) -> APIRouter:
    router = APIRouter()
    output_root = Path(
        os.getenv("TINYBOX_GPU_OUTPUT_DIR", str(data_dir / "gpu-outputs"))
    )
    output_root.mkdir(parents=True, exist_ok=True)

    def _remove_dir_root_safe(target_dir: Path) -> None:
        shutil.rmtree(target_dir, ignore_errors=True)
        if target_dir.exists():
            try:
                docker_client.containers.run(
                    image="alpine:latest",
                    command=["sh", "-c", "rm -rf /target/* /target/.[!.]* /target/..?*"],
                    volumes={str(target_dir): {"bind": "/target", "mode": "rw"}},
                    remove=True,
                    network_mode="none",
                    mem_limit="64m",
                    pids_limit=32,
                )
            except Exception:
                pass
            shutil.rmtree(target_dir, ignore_errors=True)

    def _cleanup_expired_outputs() -> None:
        cutoff = time.time() - GPU_OUTPUT_RETENTION_SEC
        if not output_root.exists():
            return
        active_lease_id = active_gpu_lease["lease_id"] if active_gpu_lease else None
        for entry in output_root.iterdir():
            if not entry.is_dir():
                continue
            if active_lease_id and entry.name == re.sub(r"[^a-zA-Z0-9_-]", "_", active_lease_id):
                continue
            try:
                if entry.stat().st_mtime < cutoff:
                    _remove_dir_root_safe(entry)
            except OSError:
                pass

    async def _finalize_gpu_container(
        container_id: str,
        lease_id: str,
        reason: str,
    ) -> str:
        global active_gpu_lease
        logs_snapshot = ""
        try:
            c = docker_client.containers.get(container_id)
            try:
                logs_snapshot = c.logs(tail=300).decode("utf-8", errors="replace")
            except Exception:
                logs_snapshot = ""
            c.remove(force=True)
        except NotFound:
            pass
        except Exception:
            pass
        finally:
            if logs_snapshot:
                last_logs_cache[container_id] = logs_snapshot
                last_logs_cache[container_id[:12]] = logs_snapshot
            output_dir = _safe_lease_dir(output_root, lease_id)
            _enforce_output_cap(output_dir)
            if output_dir.exists():
                try:
                    os.utime(output_dir, None)
                except OSError:
                    pass
            if active_gpu_lease and active_gpu_lease.get("full_id") == container_id:
                active_gpu_lease = None
            if gpu_lock.locked():
                gpu_lock.release()
            _cleanup_expired_outputs()

        await asyncio.to_thread(
            _notify_control_plane_sync,
            control_plane_url,
            node_name,
            api_key,
            lease_id,
            container_id[:12],
            reason,
            logs_snapshot,
        )
        return logs_snapshot

    async def _watchdog(container_id: str, lease_id: str, expires_at: float) -> None:
        while True:
            remaining = expires_at - time.time()
            if remaining <= 0:
                await _finalize_gpu_container(container_id, lease_id, "expired")
                return
            await asyncio.sleep(min(5.0, remaining))
            if not active_gpu_lease or active_gpu_lease.get("full_id") != container_id:
                return
            try:
                c = docker_client.containers.get(container_id)
                c.reload()
                if c.status in ("exited", "dead"):
                    await _finalize_gpu_container(container_id, lease_id, "completed")
                    return
            except NotFound:
                await _finalize_gpu_container(container_id, lease_id, "completed")
                return
            except Exception:
                pass

    @router.get("/gpu/status", dependencies=[Depends(verify_api_key)])
    def get_gpu_status():
        _cleanup_expired_outputs()
        if not GPU_ENABLED:
            return {
                "gpu_enabled": False,
                "available": False,
                "seconds_remaining": 0,
                "gpu_model": None,
                "gpu_vram_mb": None,
            }
        if not active_gpu_lease:
            return {
                "gpu_enabled": True,
                "available": True,
                "seconds_remaining": 0,
                "job": None,
                "job_id": None,
                "gpu_model": GPU_MODEL,
                "gpu_vram_mb": GPU_VRAM_MB,
            }
        rem = max(0, int(active_gpu_lease["expires_at"] - time.time()))
        return {
            "gpu_enabled": True,
            "available": False,
            "seconds_remaining": rem,
            "job": active_gpu_lease["name"],
            "job_id": active_gpu_lease["id"],
            "gpu_model": GPU_MODEL,
            "gpu_vram_mb": GPU_VRAM_MB,
        }

    @router.post("/gpu/lease", dependencies=[Depends(verify_api_key)], status_code=201)
    async def start_gpu_lease(req: GpuLeaseRequest):
        global active_gpu_lease
        if not GPU_ENABLED:
            raise HTTPException(status_code=503, detail="GPU leases are not enabled on this node.")
        can_accept, deny_reason = check_can_accept_workload(requested_mem_mb=4096)
        if not can_accept:
            raise HTTPException(status_code=503, detail=deny_reason)
        if req.image not in ALLOWED_GPU_IMAGES:
            raise HTTPException(
                status_code=400,
                detail=f"Allowed GPU images: {sorted(ALLOWED_GPU_IMAGES)}",
            )

        duration = min(req.duration_sec, GPU_MAX_DURATION_SEC)
        if gpu_lock.locked():
            rem = (
                max(1, int(active_gpu_lease["expires_at"] - time.time()))
                if active_gpu_lease
                else duration
            )
            raise HTTPException(status_code=409, detail=f"GPU busy. Try again in {rem}s.")

        await gpu_lock.acquire()
        try:
            _cleanup_expired_outputs()
            output_dir = _safe_lease_dir(output_root, req.lease_id)
            output_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(output_dir, 0o777)
            except OSError:
                pass
            expires_at = time.time() + duration

            container = docker_client.containers.run(
                image=req.image,
                name=req.name,
                command=req.command,
                environment=req.env or {},
                detach=True,
                mem_limit="4g",
                memswap_limit="4g",
                pids_limit=256,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                restart_policy={"Name": "no"},
                volumes={str(output_dir): {"bind": "/output", "mode": "rw"}},
                device_requests=[DeviceRequest(count=1, capabilities=[["gpu"]])],
                labels={
                    "managed-by": "vps-worker",
                    "tier": "gpu-lease",
                    "lease-id": req.lease_id,
                },
            )
            active_gpu_lease = {
                "id": container.short_id,
                "full_id": container.id,
                "lease_id": req.lease_id,
                "name": container.name,
                "expires_at": expires_at,
            }
            asyncio.create_task(_watchdog(container.id, req.lease_id, expires_at))
            return {
                "id": container.short_id,
                "name": container.name,
                "expires_at": int(expires_at),
                "duration_sec": duration,
            }
        except (APIError, Exception) as exc:
            active_gpu_lease = None
            if gpu_lock.locked():
                gpu_lock.release()
            raise HTTPException(status_code=400, detail=str(exc))

    @router.delete("/gpu/lease/{container_id}", dependencies=[Depends(verify_api_key)])
    async def stop_gpu_lease(container_id: str):
        if active_gpu_lease and (
            active_gpu_lease["id"] == container_id
            or active_gpu_lease["full_id"] == container_id
        ):
            logs = await _finalize_gpu_container(
                active_gpu_lease["full_id"],
                active_gpu_lease["lease_id"],
                "cancelled",
            )
            return {"ok": True, "id": container_id, "logs_snapshot": logs}
        try:
            c = docker_client.containers.get(container_id)
            if c.labels.get("tier") == "gpu-lease":
                lease_id = c.labels.get("lease-id", container_id)
                logs = await _finalize_gpu_container(c.id, lease_id, "cancelled")
                return {"ok": True, "id": container_id, "logs_snapshot": logs}
        except NotFound:
            pass
        return {"ok": True, "id": container_id, "logs_snapshot": last_logs_cache.get(container_id, "")}

    @router.get("/gpu/lease/{container_id}/logs", dependencies=[Depends(verify_api_key)])
    def get_gpu_lease_logs(container_id: str, tail: int = Query(default=200, ge=1, le=500)):
        try:
            c = docker_client.containers.get(container_id)
            if c.labels.get("tier") != "gpu-lease":
                raise HTTPException(status_code=403, detail="Not a GPU lease container")
            raw = c.logs(tail=tail).decode("utf-8", errors="replace")
            return {"id": c.short_id, "logs": raw, "running": c.status == "running"}
        except NotFound:
            return {
                "id": container_id,
                "logs": last_logs_cache.get(container_id, ""),
                "running": False,
            }

    @router.get("/gpu/lease/{lease_id}/output", dependencies=[Depends(verify_api_key)])
    def get_gpu_lease_output(lease_id: str, file: Optional[str] = Query(default=None)):
        output_dir = _safe_lease_dir(output_root, lease_id)
        if not output_dir.exists():
            if file:
                raise HTTPException(status_code=404, detail="Output file not found or expired.")
            return {"lease_id": lease_id, "total_bytes": 0, "files": []}

        if file:
            cleaned = file.lstrip("/")
            target = (output_dir / cleaned).resolve()
            if output_dir.resolve() not in target.parents or not target.is_file():
                raise HTTPException(status_code=404, detail="Output file not found.")
            return FileResponse(path=str(target), filename=target.name)

        entries: List[dict] = []
        total_bytes = 0
        for root, _, fnames in os.walk(output_dir):
            for fname in sorted(fnames):
                p = Path(root) / fname
                try:
                    if p.is_symlink() or not p.is_file():
                        continue
                    sz = p.stat().st_size
                    total_bytes += sz
                    entries.append(
                        {"path": str(p.relative_to(output_dir)), "size": sz}
                    )
                except OSError:
                    pass

        return {"lease_id": lease_id, "total_bytes": total_bytes, "files": entries}

    return router
