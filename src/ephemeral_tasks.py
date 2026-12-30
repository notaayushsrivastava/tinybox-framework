import asyncio
import base64
import json
import os
import re
import shutil
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from docker.errors import APIError, NotFound
from docker.types import DeviceRequest
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from gpu_leases import GPU_ENABLED, gpu_lock
from host_guard import check_can_accept_workload

TASK_OUTPUT_RETENTION_SEC = int(os.getenv("TINYBOX_TASK_OUTPUT_RETENTION_SEC", "1800"))
TASK_CPU_OUTPUT_MAX_BYTES = 64 * 1024 * 1024   # 64 MB cap for CPU tasks
TASK_GPU_OUTPUT_MAX_BYTES = 256 * 1024 * 1024  # 256 MB cap for GPU scope
TASK_INPUT_MAX_BYTES = 5 * 1024 * 1024         # 5 MB total input files cap

ALLOWED_TASK_IMAGES = {
    "python:3.12-alpine",
    "node:20-alpine",
    "alpine:latest",
    "tinybox-gpu-py312:latest",
    "nvidia/cuda:12.4.1-runtime-ubuntu22.04",
}

active_tasks: Dict[str, dict] = {}
completed_tasks_cache: Dict[str, dict] = {}


class TaskInputFile(BaseModel):
    path: str = Field(..., min_length=1, max_length=160)
    content: str = ""
    encoding: str = Field(default="utf8", pattern=r"^(utf8|base64)$")


class EphemeralTaskRequest(BaseModel):
    task_id: str = Field(..., min_length=4, max_length=64)
    runtime: str = Field(default="python", pattern=r"^(python|node|bash|cuda)$")
    image: str
    code: Optional[str] = None
    command: Optional[List[str]] = None
    input: Optional[Any] = None
    input_files: Optional[List[TaskInputFile]] = None
    env: Optional[Dict[str, str]] = None
    scopes: List[str] = Field(default_factory=list)
    returns: List[str] = Field(default_factory=lambda: ["stdout", "stderr", "json", "files"])
    mem_limit: str = Field(default="256m", pattern=r"^(128|256|512)m$")
    timeout_sec: int = Field(default=60, ge=5, le=300)
    wait_sec: int = Field(default=25, ge=0, le=25)


def _safe_task_dir(root: Path, task_id: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9_-]", "_", task_id)
    target = (root / safe).resolve()
    if root.resolve() not in target.parents:
        raise HTTPException(status_code=400, detail="Invalid task ID")
    return target


def _dir_size(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for r, _, fnames in os.walk(path):
        for fn in fnames:
            fp = os.path.join(r, fn)
            try:
                if not os.path.islink(fp):
                    total += os.path.getsize(fp)
            except OSError:
                pass
    return total


def _enforce_output_cap(output_dir: Path, max_bytes: int) -> None:
    if not output_dir.exists() or _dir_size(output_dir) <= max_bytes:
        return
    files: List[tuple[int, Path]] = []
    for r, _, fnames in os.walk(output_dir):
        for fn in fnames:
            p = Path(r) / fn
            try:
                if not p.is_symlink():
                    files.append((p.stat().st_size, p))
            except OSError:
                pass
    files.sort(key=lambda item: item[0], reverse=True)
    for _, p in files:
        if _dir_size(output_dir) <= max_bytes:
            break
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def _collect_outputs(output_dir: Path, returns: List[str], max_bytes: int) -> tuple[Any, List[dict]]:
    if not output_dir.exists():
        return None, []
    _enforce_output_cap(output_dir, max_bytes)
    result_json: Any = None
    if "json" in returns:
        rj_path = output_dir / "result.json"
        if rj_path.is_file() and rj_path.stat().st_size <= 1024 * 1024:
            try:
                result_json = json.loads(rj_path.read_text(encoding="utf-8"))
            except Exception:
                result_json = None

    files: List[dict] = []
    if "files" in returns:
        for r, _, fnames in os.walk(output_dir):
            for fn in sorted(fnames):
                p = Path(r) / fn
                try:
                    if p.is_symlink() or not p.is_file():
                        continue
                    files.append({"path": str(p.relative_to(output_dir)), "size": p.stat().st_size})
                except OSError:
                    pass
    return result_json, files


def _notify_task_webhook_sync(
    control_plane_url: str,
    node_name: str,
    api_key: str,
    payload: dict,
) -> None:
    if not control_plane_url or not api_key:
        return
    url = f"{control_plane_url.rstrip('/')}/api/v1/tasks/webhook/completed"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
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
        pass


def create_ephemeral_tasks_router(
    docker_client,
    verify_api_key,
    data_dir: Path,
    node_name: str,
    control_plane_url: str,
    api_key: str,
) -> APIRouter:
    router = APIRouter()
    tasks_root = data_dir / "ephemeral-tasks"
    input_root = tasks_root / "inputs"
    output_root = tasks_root / "outputs"
    input_root.mkdir(parents=True, exist_ok=True)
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
        cutoff = time.time() - TASK_OUTPUT_RETENTION_SEC
        if not output_root.exists():
            return
        for entry in output_root.iterdir():
            if not entry.is_dir():
                continue
            if entry.name in active_tasks:
                continue
            try:
                if entry.stat().st_mtime < cutoff:
                    _remove_dir_root_safe(entry)
            except OSError:
                pass

    def _finalize_task_sync(
        task_id: str,
        container_id: str,
        input_dir: Path,
        output_dir: Optional[Path],
        returns: List[str],
        start_time: float,
        forced_status: Optional[str],
        has_gpu: bool,
    ) -> dict:
        stdout_str = ""
        stderr_str = ""
        exit_code: Optional[int] = None
        status = forced_status or "completed"

        try:
            c = docker_client.containers.get(container_id)
            c.reload()
            if forced_status is None:
                exit_code = c.attrs.get("State", {}).get("ExitCode")
                status = "completed" if exit_code == 0 else "failed"
            if "stdout" in returns:
                stdout_str = c.logs(stdout=True, stderr=False, tail=400).decode(
                    "utf-8", errors="replace"
                )[-65536:]
            if "stderr" in returns:
                stderr_str = c.logs(stdout=False, stderr=True, tail=400).decode(
                    "utf-8", errors="replace"
                )[-65536:]
            c.remove(force=True)
        except NotFound:
            pass
        except Exception as exc:
            if not stderr_str:
                stderr_str = str(exc)
            if status == "completed":
                status = "failed"
        finally:
            shutil.rmtree(input_dir, ignore_errors=True)
            active_tasks.pop(task_id, None)
            if has_gpu and gpu_lock.locked():
                gpu_lock.release()

        max_out = TASK_GPU_OUTPUT_MAX_BYTES if has_gpu else TASK_CPU_OUTPUT_MAX_BYTES
        result_json, files = (
            _collect_outputs(output_dir, returns, max_out) if output_dir else (None, [])
        )
        if output_dir and output_dir.exists():
            try:
                os.utime(output_dir, None)
            except OSError:
                pass

        duration_ms = int((time.time() - start_time) * 1000)
        summary = {
            "task_id": task_id,
            "docker_id": container_id[:12],
            "status": status,
            "exit_code": exit_code,
            "duration_ms": duration_ms,
            "stdout": stdout_str,
            "stderr": stderr_str,
            "result_json": result_json,
            "files": files,
        }
        completed_tasks_cache[task_id] = summary
        _cleanup_expired_outputs()
        return summary

    async def _background_watchdog(
        task_id: str,
        container_id: str,
        input_dir: Path,
        output_dir: Optional[Path],
        returns: List[str],
        start_time: float,
        deadline: float,
        has_gpu: bool,
    ) -> None:
        forced_status: Optional[str] = None
        while True:
            if task_id not in active_tasks:
                return
            remaining = deadline - time.time()
            if remaining <= 0:
                forced_status = "timed_out"
                break
            try:
                c = docker_client.containers.get(container_id)
                c.reload()
                if c.status in ("exited", "dead"):
                    break
            except NotFound:
                break
            except Exception:
                pass
            await asyncio.sleep(min(1.5, remaining))

        summary = await asyncio.to_thread(
            _finalize_task_sync,
            task_id,
            container_id,
            input_dir,
            output_dir,
            returns,
            start_time,
            forced_status,
            has_gpu,
        )
        await asyncio.to_thread(
            _notify_task_webhook_sync,
            control_plane_url,
            node_name,
            api_key,
            summary,
        )

    @router.post("/tasks/run", dependencies=[Depends(verify_api_key)])
    async def run_ephemeral_task(req: EphemeralTaskRequest):
        if req.image not in ALLOWED_TASK_IMAGES:
            raise HTTPException(status_code=400, detail="Disallowed task image.")

        req_mem_mb = int(req.mem_limit.rstrip("m"))
        can_accept, deny_reason = check_can_accept_workload(requested_mem_mb=req_mem_mb)
        if not can_accept:
            raise HTTPException(status_code=503, detail=deny_reason)

        scopes = set(req.scopes)
        wants_gpu = "gpu:exclusive" in scopes
        if wants_gpu:
            if not GPU_ENABLED:
                raise HTTPException(status_code=503, detail="GPU scope not enabled on this node.")
            if gpu_lock.locked():
                raise HTTPException(status_code=409, detail="GPU slot is currently busy.")
            await gpu_lock.acquire()

        input_dir = _safe_task_dir(input_root, req.task_id)
        output_dir: Optional[Path] = None
        try:
            _cleanup_expired_outputs()
            input_dir.mkdir(parents=True, exist_ok=True)

            # Stage /input.json
            env = dict(req.env or {}) if "env:inject" in scopes else {}
            if req.input is not None:
                input_json_str = json.dumps(req.input)
                (input_dir / "input.json").write_text(input_json_str, encoding="utf-8")
                if len(input_json_str) <= 32768:
                    env["TINYBOX_INPUT"] = input_json_str

            # Stage optional input_files under /input/
            total_in_bytes = 0
            for item in req.input_files or []:
                cleaned = item.path.lstrip("/")
                dest = (input_dir / cleaned).resolve()
                if input_dir.resolve() not in dest.parents:
                    raise HTTPException(status_code=400, detail=f"Invalid input_files path: {item.path}")
                raw = (
                    base64.b64decode(item.content)
                    if item.encoding == "base64"
                    else item.content.encode("utf-8")
                )
                total_in_bytes += len(raw)
                if total_in_bytes > TASK_INPUT_MAX_BYTES:
                    raise HTTPException(status_code=400, detail="Input files exceed 5 MB cap.")
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(raw)

            # Determine command & inline script
            cmd = req.command
            if req.code:
                ext = {"python": "py", "node": "js", "bash": "sh", "cuda": "py"}.get(
                    req.runtime, "sh"
                )
                script_file = input_dir / f"main.{ext}"
                script_file.write_text(req.code, encoding="utf-8")
                if not cmd:
                    if req.runtime in ("python", "cuda"):
                        cmd = ["python3", "/input/main.py"]
                    elif req.runtime == "node":
                        cmd = ["node", "/input/main.js"]
                    else:
                        cmd = ["sh", "/input/main.sh"]

            if not cmd:
                raise HTTPException(status_code=400, detail="Either code or command is required.")

            volumes: Dict[str, dict] = {
                str(input_dir): {"bind": "/input", "mode": "ro"},
            }
            if (input_dir / "input.json").exists():
                volumes[str(input_dir / "input.json")] = {"bind": "/input.json", "mode": "ro"}

            # Ensure staged /input files are world-readable inside cap_drop=["ALL"] containers
            try:
                os.chmod(input_dir, 0o755)
                for r, dirs, files in os.walk(input_dir):
                    for d in dirs:
                        os.chmod(os.path.join(r, d), 0o755)
                    for f in files:
                        os.chmod(os.path.join(r, f), 0o644)
            except OSError:
                pass

            if "artifacts:write" in scopes:
                output_dir = _safe_task_dir(output_root, req.task_id)
                output_dir.mkdir(parents=True, exist_ok=True)
                try:
                    os.chmod(output_dir, 0o777)
                except OSError:
                    pass
                volumes[str(output_dir)] = {"bind": "/output", "mode": "rw"}

            network_mode = "bridge" if "network:internet" in scopes else "none"
            run_kwargs: Dict[str, Any] = {
                "image": req.image,
                "name": f"ephem-{req.task_id[:12]}",
                "command": cmd,
                "environment": env,
                "detach": True,
                "network_mode": network_mode,
                "mem_limit": "4g" if wants_gpu else req.mem_limit,
                "memswap_limit": "4g" if wants_gpu else req.mem_limit,
                "cpu_quota": 50000,
                "cpu_period": 100000,
                "pids_limit": 256 if wants_gpu else 100,
                "cap_drop": ["ALL"],
                "security_opt": ["no-new-privileges:true"],
                "restart_policy": {"Name": "no"},
                "volumes": volumes,
                "labels": {
                    "managed-by": "vps-worker",
                    "tier": "ephemeral-task",
                    "task-id": req.task_id,
                },
            }
            if wants_gpu:
                run_kwargs["device_requests"] = [DeviceRequest(count=1, capabilities=[["gpu"]])]

            start_time = time.time()
            container = docker_client.containers.run(**run_kwargs)
            deadline = start_time + req.timeout_sec

            active_tasks[req.task_id] = {
                "container_id": container.id,
                "input_dir": input_dir,
                "output_dir": output_dir,
                "returns": req.returns,
                "start_time": start_time,
                "has_gpu": wants_gpu,
            }

            # Hybrid sync wait up to wait_sec
            sync_until = min(deadline, start_time + req.wait_sec)
            while time.time() < sync_until:
                try:
                    container.reload()
                    if container.status in ("exited", "dead"):
                        return await asyncio.to_thread(
                            _finalize_task_sync,
                            req.task_id,
                            container.id,
                            input_dir,
                            output_dir,
                            req.returns,
                            start_time,
                            None,
                            wants_gpu,
                        )
                except NotFound:
                    break
                await asyncio.sleep(0.25)

            # Timed out during sync window?
            if time.time() >= deadline:
                return await asyncio.to_thread(
                    _finalize_task_sync,
                    req.task_id,
                    container.id,
                    input_dir,
                    output_dir,
                    req.returns,
                    start_time,
                    "timed_out",
                    wants_gpu,
                )

            # Hand off to background watchdog for async completion
            asyncio.create_task(
                _background_watchdog(
                    req.task_id,
                    container.id,
                    input_dir,
                    output_dir,
                    req.returns,
                    start_time,
                    deadline,
                    wants_gpu,
                )
            )
            return {
                "task_id": req.task_id,
                "docker_id": container.short_id,
                "status": "running",
            }
        except HTTPException:
            shutil.rmtree(input_dir, ignore_errors=True)
            if wants_gpu and gpu_lock.locked():
                gpu_lock.release()
            raise
        except (APIError, Exception) as exc:
            shutil.rmtree(input_dir, ignore_errors=True)
            if wants_gpu and gpu_lock.locked():
                gpu_lock.release()
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/tasks/{task_id}/status", dependencies=[Depends(verify_api_key)])
    def get_ephemeral_task_status(task_id: str):
        if task_id in completed_tasks_cache:
            return completed_tasks_cache[task_id]
        if task_id in active_tasks:
            return {
                "task_id": task_id,
                "docker_id": active_tasks[task_id]["container_id"][:12],
                "status": "running",
            }
        raise HTTPException(status_code=404, detail="Task not found on worker.")

    @router.delete("/tasks/{task_id}", dependencies=[Depends(verify_api_key)])
    async def cancel_ephemeral_task(task_id: str):
        info = active_tasks.get(task_id)
        if not info:
            return {"ok": True, "task_id": task_id}
        await asyncio.to_thread(
            _finalize_task_sync,
            task_id,
            info["container_id"],
            info["input_dir"],
            info["output_dir"],
            info["returns"],
            info["start_time"],
            "cancelled",
            info["has_gpu"],
        )
        return {"ok": True, "task_id": task_id}

    @router.get("/tasks/{task_id}/output", dependencies=[Depends(verify_api_key)])
    def get_ephemeral_task_output(task_id: str, file: Optional[str] = Query(default=None)):
        output_dir = _safe_task_dir(output_root, task_id)
        if not output_dir.exists():
            raise HTTPException(status_code=404, detail="Task output not found or expired.")
        if file:
            cleaned = file.lstrip("/")
            target = (output_dir / cleaned).resolve()
            if output_dir.resolve() not in target.parents or not target.is_file():
                raise HTTPException(status_code=404, detail="Artifact not found.")
            return FileResponse(path=str(target), filename=target.name)
        _, files = _collect_outputs(output_dir, ["files"], TASK_GPU_OUTPUT_MAX_BYTES)
        return {"task_id": task_id, "files": files}

    return router
