"""Versioned EPLAN archives. The caller owns the lock and validates the open project."""
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4


def _native():
    from api.actions import safe_archive
    return safe_archive


def _disk_number(path: Path) -> int:
    # Resolve mounted volumes by actual path, not drive letter. Never interpolate a
    # caller-supplied path into a command; fail closed on ambiguous/virtual disks.
    script = """
    $ErrorActionPreference = 'Stop'
    $d = @(Get-Volume -FilePath $env:ARCHIVE_LOCATION | Get-Partition | Get-Disk)
    if ($d.Count -ne 1 -or $d[0].BusType -notin 'ATA','SATA','SAS','NVMe','USB','SD','MMC') {
        exit 1
    }
    $d[0].Number
    """
    shell = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        output = subprocess.check_output(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
            env={**os.environ, "ARCHIVE_LOCATION": str(path)}, timeout=20,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return int(output)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"Cannot identify a physical disk for {path}") from exc


def _folder(root: str, project: str) -> Path:
    if not Path(project).is_absolute() or Path(project).suffix.lower() != ".elk":
        raise ValueError("Expected an absolute .elk path")
    if not Path(root).is_absolute():
        raise ValueError("Expected an absolute archive root")
    key = hashlib.sha256(os.path.normcase(project).casefold().encode()).hexdigest()[:20]
    folder = Path(root).resolve() / key
    if folder.resolve() != folder or any(p.lower().endswith(".edb") for p in folder.parts):
        raise ValueError("Archive directory cannot be a link or inside a project database")
    return folder


def _write(path: Path, data: dict):
    temp = path.with_name(f".{uuid4().hex}.tmp")
    try:
        with temp.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _load(folder: Path, project: str) -> dict:
    path = folder / "state.json"
    if not path.exists():
        return dict(project_path=project, latest=None, last_verified=None, last_copy=None,
                    last_failure=None, evening=None)
    state = json.loads(path.read_text(encoding="utf-8"))
    if Path(state["project_path"]) != Path(project):
        raise ValueError("Archive state belongs to another project")
    for record in (state["latest"], state["last_verified"]):
        if record:
            archive = Path(record["path"])
            if archive.resolve().parent != folder or archive.suffix.lower() != ".zw1":
                raise ValueError("Foreign archive path in state")
    return state


def _space(folder: Path, expected: int):
    reserve = int(os.environ.get("EPLAN_MCP_ARCHIVE_MIN_FREE_GIB", "10"))
    if reserve < 1 or shutil.disk_usage(folder).free <= (reserve << 30) + expected:
        raise ValueError(f"Insufficient free space or invalid reserve ({reserve} GiB) on {folder}")


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _check(record: dict, path: Path):
    if _digest(path) != record["sha256"]:
        raise ValueError(f"SHA-256 mismatch for {path}")


def _replicate(record: dict, folder: Path, now: datetime) -> dict:
    src = Path(record["path"])
    folder.mkdir(exist_ok=True, parents=True)
    first, second = _disk_number(src), _disk_number(folder)
    if first is None or second is None or first == second:
        raise ValueError("Cannot confirm a different physical disk for weekly archive")
    _space(folder, record["size"])
    _check(record, src)
    target = folder / f"{now:%Y%m%d-%H%M%S}-weekly-{uuid4().hex[:12]}.zw1"
    temp = target.with_suffix(".partial")
    with src.open("rb") as source, temp.open("xb") as output:
        shutil.copyfileobj(source, output)
        output.flush()
        os.fsync(output.fileno())
    _check(record, temp)
    temp.rename(target)
    copied = dict(record, path=str(target), source=str(src), copied_at=now.isoformat())
    _write(target.with_suffix(".json"), copied)
    return copied


def archive_status(project_path: str, primary: str) -> dict:
    """Read the recorded history without triggering a backup or restore."""
    try:
        return {"success": True, **_load(_folder(primary, project_path), project_path)}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"success": False, "error": str(exc)}


def _due(record: dict | None, key: str, now: datetime, interval: timedelta) -> bool:
    if not record or not Path(record["path"]).is_file():
        return True
    age = now - datetime.fromisoformat(record[key])
    return age < timedelta(0) or age >= interval


def run_cycle(project_path: str, primary: str, secondary: str | None,
              reason: str = "scheduled", *, now: datetime | None = None) -> dict:
    """Run one cycle. A bulk checkpoint always creates a new file, without a restore."""
    now = now or datetime.now().astimezone()
    today = now.date().isoformat()
    flags = dict(created=False, verified=False, copied=False, archive_path=None)
    if reason not in {"scheduled", "bulk", "daily", "weekly", "verify"}:
        return dict(flags, success=False, error="Unknown archive reason")
    try:
        folder = _folder(primary, project_path)
        folder.mkdir(exist_ok=True, parents=True)
        state = _load(folder, project_path)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return dict(flags, success=False, error=str(exc))

    scheduled = reason == "scheduled"
    failure = state.get("last_failure")
    phase = "plan"
    response = {}
    delay_copy = False
    try:
        if scheduled and failure:
            elapsed = now - datetime.fromisoformat(failure["at"])
            if timedelta(0) <= elapsed < timedelta(hours=1):
                if failure["phase"] != "copy":
                    return dict(state, **flags, success=False, skipped="retry_delay", **failure)
                delay_copy = True
        latest, good = state["latest"], state["last_verified"]
        if good and not Path(good["path"]).is_file():
            good = None
        missing = not latest or not Path(latest["path"]).is_file()
        evening = scheduled and now.hour >= 18 and state.get("evening") != today
        create = reason in {"daily", "bulk"} or (missing and (reason != "weekly" or not good))
        if scheduled:
            create = evening or _due(latest, "created_at", now, timedelta(hours=2))
        if reason == "weekly" and not secondary:
            raise ValueError("Weekly archive needs a secondary root")
        if create:
            phase = "create"
            _space(folder, latest["size"] if latest else 0)
            kind = "daily" if evening else reason
            path = folder / f"{now:%Y%m%d-%H%M%S}-{kind}-{uuid4().hex[:12]}.zw1"
            flags["archive_path"] = str(path)
            response = _native().create_archive(project_path, str(path))
            if response.get("success") is not True:
                raise RuntimeError(response.get("error") or "Native backup failed")
            size = path.stat().st_size
            if not size or not response.get("baseline"):
                raise ValueError("Empty archive or missing model baseline")
            latest = dict(path=str(path), created_at=now.isoformat(), reason=kind,
                          baseline=response["baseline"], size=size, sha256=_digest(path))
            _write(path.with_suffix(".json"), latest)
            state["latest"] = latest
            flags["created"] = True
            _write(folder / "state.json", state)

        verify = reason in {"verify", "daily"} or (reason == "weekly" and not good)
        if scheduled:
            verify = evening or not good or good["verified_at"][:10] != today
        if verify:
            phase = "verify"
            path = Path(latest["path"])
            flags["archive_path"] = str(path)
            _check(latest, path)
            response = _native().verify_archive(project_path, str(path), latest["baseline"])
            if response.get("success") is not True:
                raise RuntimeError(response.get("error") or "Native restore check failed")
            _check(latest, path)
            good = dict(latest, verified_at=now.isoformat())
            _write(path.with_suffix(".json"), good)
            state["last_verified"] = state["latest"] = good
            flags["verified"] = True
            if now.hour >= 18 and good["created_at"][:10] == today and good["reason"] == "daily":
                state["evening"] = today
            _write(folder / "state.json", state)

        if reason == "weekly" or (scheduled and secondary and
                                  _due(state["last_copy"], "copied_at", now, timedelta(days=7))):
            if delay_copy:
                return dict(state, **flags, success=False, skipped="retry_delay", **failure)
            phase = "copy"
            response = {}
            state["last_copy"] = _replicate(good, _folder(secondary, project_path), now)
            flags["copied"] = True
            flags["archive_path"] = good["path"]

        if any(flags.values()):
            if failure and flags.get({"create": "created", "verify": "verified",
                                      "copy": "copied"}.get(failure["phase"])):
                state["last_failure"] = None
            _write(folder / "state.json", state)
        return dict(state, **flags, success=True)
    except Exception as exc:
        failure = dict(at=now.isoformat(), error=str(exc), phase=phase)
        for field in ("outcome", "pendingResult", "pendingScript", "staging_path", "scratch_path"):
            if field in response:
                failure[field] = response[field]
        if phase == "create" and "errorType" in response:
            failure["errorType"] = response["errorType"]
        if (isinstance(exc, (TimeoutError, subprocess.TimeoutExpired))
                or (response.get("sent") is not False and
                    (response.get("timed_out") or response.get("errorType") == "EplanActionTimeout"))):
            failure["outcome"] = "unknown"
        state["last_failure"] = failure
        try:
            _write(folder / "state.json", state)
        except (OSError, ValueError, TypeError) as save_error:
            failure["state_error"] = str(save_error)
        return dict(state, **flags, success=False, **failure)
