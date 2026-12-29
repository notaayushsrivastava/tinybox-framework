"""
TinyBox Framework — Rollback-Safe Auto-Updater
Supports periodic background checks (default 6h), Windows Tray / CLI triggers (/local/update),
and remote Admin triggers (/system/update via X-API-Key).
"""
import asyncio
import datetime
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from fastapi import APIRouter, Depends, HTTPException, Request

from host_guard import is_loopback_host

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"

AUTO_UPDATE_ENABLED = os.getenv("TINYBOX_AUTO_UPDATE", "true").lower() in (
    "1",
    "true",
    "yes",
)
UPDATE_CHANNEL = os.getenv("TINYBOX_UPDATE_CHANNEL", "main").strip().lower()
if UPDATE_CHANNEL not in ("main", "release"):
    UPDATE_CHANNEL = "main"
UPDATE_INTERVAL_HOURS = max(1, int(os.getenv("TINYBOX_UPDATE_INTERVAL_HOURS", "6")))
REPO_SLUG = os.getenv("TINYBOX_REPO_SLUG", "notaayushsrivastava/tinybox-framework").strip()

_update_lock = asyncio.Lock()
_last_check_iso: Optional[str] = None
_last_result_msg: Optional[str] = None


def _run_git(args: list[str], timeout: int = 45) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def get_current_commit(short: bool = True) -> str:
    try:
        res = _run_git(["rev-parse", "--short", "HEAD"] if short else ["rev-parse", "HEAD"], timeout=5)
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return "unknown"


def _fetch_latest_release_tag() -> Optional[str]:
    url = f"https://api.github.com/repos/{REPO_SLUG}/releases/latest"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "tinybox-framework-updater",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            data = json.loads(res.read().decode("utf-8"))
            tag = data.get("tag_name")
            return str(tag).strip() if tag else None
    except Exception:
        return None


def _validate_and_install_deps_sync(prev_sha: str) -> tuple[bool, Optional[str]]:
    # 1. Re-install pip requirements only if requirements.txt changed
    diff = _run_git(["diff", "--name-only", prev_sha, "HEAD"], timeout=10)
    changed_files = set(diff.stdout.splitlines()) if diff.returncode == 0 else set()
    if "requirements.txt" in changed_files:
        pip_proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "-r", str(ROOT_DIR / "requirements.txt")],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            timeout=180,
        )
        if pip_proc.returncode != 0:
            return False, f"pip install failed: {(pip_proc.stderr or pip_proc.stdout)[-300:]}"

    # 2. Syntax-validate every Python module in src/
    py_files = [str(p) for p in sorted(SRC_DIR.glob("*.py"))]
    if py_files:
        chk = subprocess.run(
            [sys.executable, "-m", "py_compile", *py_files],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if chk.returncode != 0:
            return False, f"py_compile failed: {(chk.stderr or chk.stdout)[-300:]}"

    return True, None


def _perform_update_sync() -> dict:
    global _last_check_iso, _last_result_msg
    _last_check_iso = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")

    if not (ROOT_DIR / ".git").exists():
        msg = "Not a git checkout; auto-update skipped."
        _last_result_msg = msg
        return {"ok": False, "updated": False, "rolled_back": False, "message": msg}

    prev_sha = get_current_commit(short=False)
    if prev_sha == "unknown":
        msg = "Unable to read current git HEAD."
        _last_result_msg = msg
        return {"ok": False, "updated": False, "rolled_back": False, "message": msg}

    if UPDATE_CHANNEL == "release":
        tag = _fetch_latest_release_tag()
        if not tag:
            msg = "No GitHub release tag found; staying on current version."
            _last_result_msg = msg
            return {"ok": True, "updated": False, "commit": prev_sha[:7], "message": msg}
        fetch = _run_git(["fetch", "--tags", "origin"])
        if fetch.returncode != 0:
            msg = f"git fetch failed: {fetch.stderr.strip()}"
            _last_result_msg = msg
            return {"ok": False, "updated": False, "rolled_back": False, "message": msg}
        target_res = _run_git(["rev-parse", f"refs/tags/{tag}^{{commit}}"])
        if target_res.returncode != 0:
            msg = f"Release tag {tag} not found after fetch."
            _last_result_msg = msg
            return {"ok": False, "updated": False, "rolled_back": False, "message": msg}
        target_sha = target_res.stdout.strip()
        if target_sha == prev_sha:
            msg = f"Already up to date ({tag} / {prev_sha[:7]})."
            _last_result_msg = msg
            return {"ok": True, "updated": False, "commit": prev_sha[:7], "message": msg}
        pull = _run_git(["checkout", "--force", tag])
    else:
        fetch = _run_git(["fetch", "origin", "main"])
        if fetch.returncode != 0:
            msg = f"git fetch origin main failed: {fetch.stderr.strip()}"
            _last_result_msg = msg
            return {"ok": False, "updated": False, "rolled_back": False, "message": msg}
        remote_res = _run_git(["rev-parse", "origin/main"])
        if remote_res.returncode != 0:
            msg = "Could not resolve origin/main."
            _last_result_msg = msg
            return {"ok": False, "updated": False, "rolled_back": False, "message": msg}
        target_sha = remote_res.stdout.strip()
        if target_sha == prev_sha:
            msg = f"Already up to date ({prev_sha[:7]})."
            _last_result_msg = msg
            return {"ok": True, "updated": False, "commit": prev_sha[:7], "message": msg}
        pull = _run_git(["pull", "--ff-only", "origin", "main"])

    if pull.returncode != 0:
        _run_git(["reset", "--hard", prev_sha])
        msg = f"Update pull failed and rolled back: {pull.stderr.strip()}"
        _last_result_msg = msg
        return {"ok": False, "updated": False, "rolled_back": True, "message": msg}

    valid, err = _validate_and_install_deps_sync(prev_sha)
    if not valid:
        _run_git(["reset", "--hard", prev_sha])
        msg = f"Pre-flight check failed; rolled back to {prev_sha[:7]}: {err}"
        _last_result_msg = msg
        return {"ok": False, "updated": False, "rolled_back": True, "message": msg}

    new_short = get_current_commit(short=True)
    msg = f"Updated from {prev_sha[:7]} to {new_short}. Restarting worker..."
    _last_result_msg = msg
    return {
        "ok": True,
        "updated": True,
        "rolled_back": False,
        "previous_commit": prev_sha[:7],
        "commit": new_short,
        "message": msg,
    }


async def _delayed_self_exit() -> None:
    await asyncio.sleep(1.5)
    # systemd (Restart=always) on Linux and tray_windows.py supervisor on Windows respawn cleanly
    os._exit(0)


async def run_update(is_busy_fn: Callable[[], bool], force: bool = False) -> dict:
    if _update_lock.locked():
        return {"ok": False, "updated": False, "message": "An update check is already in progress."}

    async with _update_lock:
        if not force and is_busy_fn():
            return {
                "ok": True,
                "updated": False,
                "deferred": True,
                "commit": get_current_commit(short=True),
                "message": "Update deferred because an ephemeral task or GPU lease is currently running.",
            }

        result = await asyncio.to_thread(_perform_update_sync)
        if result.get("updated"):
            asyncio.create_task(_delayed_self_exit())
        return result


async def periodic_update_loop(is_busy_fn: Callable[[], bool]) -> None:
    if not AUTO_UPDATE_ENABLED:
        return
    # Wait 5 minutes after boot before first check, then every UPDATE_INTERVAL_HOURS
    await asyncio.sleep(300)
    while True:
        try:
            await run_update(is_busy_fn=is_busy_fn, force=False)
        except Exception:
            pass
        await asyncio.sleep(UPDATE_INTERVAL_HOURS * 3600)


def get_updater_health_fields() -> dict:
    return {
        "commit_sha": get_current_commit(short=True),
        "auto_update": AUTO_UPDATE_ENABLED,
        "update_channel": UPDATE_CHANNEL,
        "last_update_check": _last_check_iso,
    }


def create_updater_router(
    verify_api_key,
    is_busy_fn: Callable[[], bool],
) -> APIRouter:
    router = APIRouter()

    @router.post("/system/update", dependencies=[Depends(verify_api_key)])
    async def remote_admin_update(force: bool = False):
        return await run_update(is_busy_fn=is_busy_fn, force=force)

    @router.post("/local/update")
    async def local_update(request: Request, force: bool = False):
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
                detail="Local update endpoint is restricted to 127.0.0.1.",
            )
        return await run_update(is_busy_fn=is_busy_fn, force=force)

    return router
