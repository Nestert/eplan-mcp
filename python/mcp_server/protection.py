"""Single writer and persistent project incidents for both MCP publishing modes."""
import hashlib
import inspect
import json
import os
import re
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from archive_versions import archive_status, run_cycle

_lock = threading.RLock()
_leases = {}
_observed = threading.local()
_CORRUPT = re.compile(
    r"NeedsDiagnostics\.marker|(?:ошибк\w*|поврежд\w*).{0,50}индекс\w*.{0,40}таблиц"
    r"|(?:индекс|index|число частей|number of parts|anzahl).{0,100}\bblob\b"
    r"|\bblob\b.{0,100}(?:индекс|index|превышает|exceed|corrupt|defekt|beschädigt)"
    r"|(?:database|project data).{0,30}(?:is corrupt|damaged)|повреждена база данных", re.I | re.S)
_PREVIEW = frozenset("live_wire_mark live_3d_move live_3d_route_wires live_3d_place_part "
                     "live_3d_add_segment live_3d_connect_ports live_3d_import_step".split())
_BULK = frozenset("live_objects_edit live_set_connection_designations live_3d_route_wires "
                  "live_assign_cable_connections live_set_panel_captions live_3d_import_step "
                  "lock_unlock_all_objects synchronize_project translate_project topology_operation "
                  "correct_connections dc_import plc_import change_layer".split())


def integrity(text):
    return isinstance(text, str) and bool(_CORRUPT.search(text))


def _problem(result):
    if isinstance(result, list):
        return next((x for r in result if (x := _problem(r))), None)
    if not isinstance(result, dict):
        return None
    if (result.get("errorType") == "ProjectIntegrity" or integrity(result.get("error"))
            or any(integrity(m) for m in result.get("eplanMessages") or [])):
        return "ProjectIntegrity"
    if result.get("sent") is not False and (
            result.get("timed_out") or result.get("outcome") == "unknown"
            or (result.get("run_id") and result.get("state") in ("running", "lost"))
            or result.get("errorType") in ("EplanActionTimeout", "EplanTimeout", "EplanNotRunning")):
        return "UnknownOutcome"
    for key in ("results", "result", "steps", "details", "response"):
        issue = _problem(result.get(key))
        if issue:
            return issue


def observe(result):
    """Preserve failures when an outer action replaces a lower-level result."""
    if hasattr(_observed, "issue"):
        _observed.issue = _observed.issue or _problem(result)


def _path(value):
    if not value or not Path(value).is_absolute() or Path(value).suffix.lower() != ".elk":
        raise ValueError("Pin an absolute .elk path with live_set_target_project first.")
    return Path(value).resolve()


def _local():
    # Packaged clients and Task Scheduler may see different AppData overlays.
    return Path.home() / ".eplan-mcp"


def protection_directory():
    folder = Path(os.getenv("EPLAN_MCP_PROTECTION_DIR") or _local() / "protection")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _file(p):
    return protection_directory() / (hashlib.sha256(os.path.normcase(str(p)).encode()).hexdigest() + ".json")


def _roots(p):
    primary = os.getenv("EPLAN_MCP_BACKUP_DIR") or str(Path(p.anchor) / "EPLAN-Backups")
    secondary = os.getenv("EPLAN_MCP_SECONDARY_DIR") or str(_local() / "weekly")
    return primary, secondary


def _fail(message):
    return dict(success=False, sent=False, error=str(message))


def _acquire(p):
    handle = _file(p).with_suffix(".lock").open("a+b")
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError as exc:
        handle.close()
        raise BlockingIOError("Project writer busy or lock unavailable. No action sent.") from exc


@contextmanager
def _writer(p):
    handle = None if p in _leases else _acquire(p)
    try:
        yield
    finally:
        if handle:
            handle.close()


def _save(p, incident):
    path = _file(p)
    temp = path.with_suffix("." + uuid.uuid4().hex)
    with temp.open("x", encoding="utf-8") as dest:
        json.dump(incident, dest, ensure_ascii=False)
        dest.flush()
        os.fsync(dest.fileno())
    temp.replace(path)
    return incident


def _record(p, reason, tool):
    return _save(p, dict(id=uuid.uuid4().hex, reason=reason, tool=tool,
                         at=datetime.now(timezone.utc).isoformat(), pid=os.getpid()))


def _marker(p):
    try:
        (p.with_suffix(".edb") / "NeedsDiagnostics.marker").stat()
        return True
    except FileNotFoundError:
        return False


def _incident(p):
    try:
        current = json.loads(_file(p).read_text("utf-8"))
        if not isinstance(current, dict) or not current.get("id"):
            raise ValueError("Invalid protection record")
        return current
    except FileNotFoundError:
        if _marker(p):
            return _record(p, "NeedsDiagnostics.marker", "preflight")


def _pinned(path):
    from api.actions import target
    p = _path(path or target.get())
    if p != _path(target.get()):
        raise ValueError("Project differs from pinned .elk")
    return p


def _check(p):
    incident = _incident(p)
    if incident:
        return dict(_fail("Write blocked. Inspect protection_status and reconcile on a copy."),
                    incident=incident, errorType="ProtectionBlocked", retry_safe=False)
    if not p.is_file() or not p.with_suffix(".edb").is_dir():
        return _fail("The pinned .elk and .edb must exist locally.")


def _api(fn):
    from functools import wraps

    @wraps(fn)
    def wrapped(*args, **kwargs):
        with _lock:
            try:
                return fn(*args, **kwargs)
            except (OSError, ValueError, TypeError) as exc:
                return _fail(exc)
    return wrapped


@_api
def protection_status(project_path: str = None) -> dict:
    """Check project write lock, diagnostics marker, incident and last verified backups."""
    from api.actions import target, fixtures
    p = _path(project_path or target.get())
    primary, secondary = _roots(p)
    busy = False
    try:
        with _writer(p):
            incident = _incident(p)
    except BlockingIOError:
        busy, incident = True, None
    marker = _marker(p)
    return dict(success=True, project_path=str(p), marker=marker, incident=incident,
                blocked=bool(busy or incident or marker), writer_busy=busy, owned=p in _leases,
                scratch=fixtures._inside_scratch(str(p)), primary=primary, secondary=secondary,
                archives=archive_status(str(p), primary))


@_api
def protection_begin(project_path: str) -> dict:
    """Reserve the pinned project for this MCP session until protection_end or process exit."""
    p = _pinned(project_path)
    if p not in _leases:
        handle = _acquire(p)
        try:
            failure = _check(p)
            if failure:
                return failure
            _leases[p] = handle
        finally:
            if p not in _leases:
                handle.close()
    return _check(p) or dict(success=True, project_path=str(p), owned=True)


@_api
def protection_end(project_path: str) -> dict:
    """Release only this session's reservation. Does not clear incidents."""
    p = _path(project_path)
    handle = _leases.pop(p, None)
    if handle:
        handle.close()
    return dict(success=True, released=bool(handle))


@_api
def protection_acknowledge(project_path: str, incident_id: str, verification: str) -> dict:
    """After manual reconciliation only. Record read-back evidence and release this incident."""
    from connection.runner import action_slot
    from eplan_connection import get_manager
    p = _pinned(project_path)
    manager = get_manager()
    with _writer(p), action_slot(getattr(manager, "pid", None)) as available:
        current = _incident(p)
        if not available or getattr(manager, "_inflight", None) or _marker(p):
            return _fail("EPLAN is busy or still requires diagnostics.")
        if not current or current["id"] != incident_id or not verification.strip():
            return _fail("Need the current incident ID and manual verification evidence.")
        if not p.is_file() or not p.with_suffix(".edb").is_dir():
            return _fail("Missing source project.")
        with _file(p).with_suffix(".history").open("a", encoding="utf8") as out:
            out.write(json.dumps(dict(current, verification=verification,
                                      resolved=datetime.now(timezone.utc).isoformat())) + "\n")
        _file(p).unlink()
        return dict(success=True, resolved=incident_id)


def _run(p, name, call, writing=True):
    if writing:
        _record(p, "InterruptedOrInProgress", name)
    _observed.issue = None
    try:
        result = call()
        issue = _observed.issue or _problem(result)
        if (issue == "ProjectIntegrity" and name.startswith("backup_")
                and isinstance(result, dict) and result.get("phase") == "verify"):
            issue = None  # restored scratch data has its own diagnostics
        if _marker(p):
            issue = "NeedsDiagnostics.marker"
        if issue:
            incident = _record(p, issue, name)
            result = dict(result if isinstance(result, dict) else {}, success=False,
                          retry_safe=False, incident=incident, outcome="unknown",
                          errorType=issue, error=(result.get("error") if isinstance(result, dict) else None)
                          or "Inspect protection_status before any further write.")
        elif writing:
            _file(p).unlink()
        return result
    except Exception as exc:
        if not writing:
            raise
        return dict(success=False, outcome="unknown", retry_safe=False, error=str(exc),
                    incident=_record(p, "UnknownOutcome", name))
    finally:
        del _observed.issue


@_api
def protection_backup(project_path: str, reason: str = "scheduled") -> dict:
    """Native ZW1 on a pinned open project. scheduled, bulk, daily, verify or weekly."""
    from api.actions import fixtures
    p = _pinned(project_path)
    if reason == "scheduled" and (fixtures._inside_scratch(str(p)) or
            any(part.casefold().endswith("recovery") for part in p.parent.parts)):
        return dict(success=True, skipped="scratch_or_recovery")
    with _writer(p):
        return _check(p) or _run(p, "backup_" + reason,
                                lambda: run_cycle(str(p), *_roots(p), reason))



def dispatch(tool, func, args, kwargs):
    """The same boundary is used by full, published and discovery calls."""
    from tool_annotations import TOOL_FLAGS
    from api.actions import fixtures, target

    name = tool.removeprefix("eplan_")
    flags = TOOL_FLAGS.get(tool, getattr(func, "__tool_flags__", "")).split()
    if name.startswith("protection_") or name.startswith("tools_"):
        return func(*args, **kwargs)
    params = inspect.signature(func).bind_partial(*args, **kwargs).arguments if args else kwargs
    if name in {"app_shutdown", "app_restart"} and params.get("force"):
        return _fail("Forced termination is disabled. Inspect pending results and EPLAN dialogs.")
    if name == "live_set_target_project":
        with _lock:
            return func(*args, **kwargs)
    writing = "project" in flags or name in {
        "backup_project", "restore_project", "close_project", "scratch_project_create",
        "live_create_project", "open_project", "scratch_project_discard"}
    if ((getattr(func, "__module__", "") == "script_tools" and params.get("dry_run", True) is True)
            or (name == "script_run" and params.get("compile_only") is True)
            or (name in _PREVIEW and params.get("apply", False) is False)
            or (name == "live_objects_edit" and params.get("dry_run", True) is True)):
        writing = False
    if not writing and (not name.startswith("live_") or name in {"live_open_projects", "live_project_templates"}):
        return func(*args, **kwargs)
    specified = next((params[k] for k in ("project_path", "project_name", "project",
                                           "expected_project", "template_project") if params.get(k)), None)
    with _lock:
        if not writing:
            try:
                p = _path(specified or target.get())
            except (ValueError, OSError):
                return func(*args, **kwargs)
            try:
                with _writer(p):
                    if not _incident(p):
                        return _run(p, name, lambda: func(*args, **kwargs), writing=False)
            except BlockingIOError:
                pass
            return func(*args, **kwargs)
        try:
            new = name in {"restore_project", "live_create_project"}
            if new or name in {"open_project", "scratch_project_create", "scratch_project_discard"}:
                p = _path(specified)
            else:
                p = _pinned(specified)
            with _writer(p):
                if new:
                    if p.exists() or p.with_suffix(".edb").exists() or _incident(p):
                        return _fail("Use a new, unused project path for creation or restore.")
                elif name != "scratch_project_discard":
                    failure = _check(p)
                    if failure:
                        return failure
                if name == "scratch_project_create":
                    from api.actions.project_live import live_open_projects
                    opened = live_open_projects()
                    if (not opened.get("success") or opened.get("count") != len(opened["projects"])
                            or p in map(_path, opened["projects"])):
                        return _fail("Filesystem clone requires a confirmed closed template. "
                                     "For open projects use protection_backup.")
                if name == "close_project" and not params.get("expected_project"):
                    return _fail("Specify expected_project to close a project.")
                scratch = fixtures._inside_scratch(str(p))
                bulk = ("destructive" in flags or name in _BULK or
                        name.startswith(("generate_", "renumber_", "import_", "update_", "remove_")))
                if not scratch and not new and bulk:
                    if "REORGANIZE" in str(params).upper():
                        return _fail("REORGANIZE only on an isolated scratch copy after manual review.")
                    snapshot = _run(p, "backup_bulk", lambda: run_cycle(str(p), *_roots(p), "bulk"))
                    if not snapshot.get("success") or not snapshot.get("created"):
                        return dict(_fail("Required ZW1 backup failed. No edit sent."), backup=snapshot)
                    failure = _check(p)
                    if failure:
                        return failure
                return _run(p, name, lambda: func(*args, **kwargs))
        except (OSError, ValueError, TypeError) as exc:
            return _fail(exc)
