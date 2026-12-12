import os
import subprocess
import sys
from pathlib import Path

import pytest
import protection as guard
from api.actions import target
from connection.shaping import ShapingMixin


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("EPLAN_MCP_PROTECTION_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("EPLAN_MCP_BACKUP_DIR", str(tmp_path / "archives"))
    path = tmp_path / "Test.elk"
    path.touch()
    path.with_suffix(".edb").mkdir()
    monkeypatch.setattr(target, "_target", str(path))
    return str(path)


def write(result, **kw):
    return guard.dispatch("eplan_live_create_page", lambda **kwargs: result, (), kw)


def test_marker_is_sticky(project):
    marker = Path(project).with_suffix(".edb") / "NeedsDiagnostics.marker"
    marker.touch()
    assert write({"success": True})["sent"] is False
    incident = guard.protection_status(project)["incident"]
    assert not guard.protection_acknowledge(project, incident["id"], "verified model")["success"]
    marker.unlink()
    assert not write({"success": True})["success"]
    assert not guard.protection_acknowledge(project, "stale", "verified model")["success"]
    assert guard.protection_acknowledge(project, incident["id"], "verified model")["success"]
    assert write({"success": True})["success"]


@pytest.mark.parametrize("response", [
    {"success": True, "eplanMessages": ["Ошибка в файле индекса таблицы 'Blob'"]},
    {"success": True, "results": [{"eplanMessages": [
        "Число частей Blob, необходимых для запрошенных данных, превышает допустимое."]}]},
    {"success": False, "errorType": "EplanActionTimeout"},
    {"success": False, "timed_out": True},
    {"success": False, "outcome": "unknown"},
])
def test_incident(project, response):
    result = write(response)
    assert not result["success"] and result["retry_safe"] is False
    assert not write({"success": True})["success"]
    assert guard.protection_status(project)["blocked"]
    assert guard.dispatch("eplan_live_wire_mark", lambda: {"success": True}, (), {})["success"]


def test_uncapped_messages(project):
    result = ShapingMixin._shape_messages(dict(success=True, eplanMessagesRaw=[
        {"text": str(i), "level": "Error"} for i in range(100)] +
        [{"text": "Index file error in table 'Blob'"}]))
    assert not result["success"] and result["errorType"] == "ProjectIntegrity"


def test_busy_and_payload_are_not_incidents(project):
    write(dict(success=False, sent=False, timed_out=True))
    assert write(dict(success=True, text="Blob index error"))["success"]
    assert not write(dict(success=True), project_path="other.elk")["success"]
    target.set_target("")
    assert not write(dict(success=True))["success"]


def test_exclusive_across_processes(project):
    assert guard.protection_begin(project)["success"]
    try:
        result = subprocess.run([sys.executable, "-c",
            "import sys;sys.path.insert(0,sys.argv[1]);import protection as g;"
            "from api.actions import target;target.set_target(sys.argv[2]);"
            "print(g.protection_begin(sys.argv[2])['success'])",
            str(Path(guard.__file__).parent), project], capture_output=True, text=True, check=True)
        assert result.stdout.strip() == "False"
        assert write(dict(success=True))["success"]
    finally:
        assert guard.protection_end(project)["success"]


def test_mass_must_snapshot_first(project, monkeypatch):
    steps = []
    def backup(*args):
        steps.append(args[-1])
        return dict(success=False, error="full disk")
    monkeypatch.setattr(guard, "run_cycle", backup)
    def batch():
        steps.append("write")
    result = guard.dispatch("eplan_live_batch", batch, (), {})
    assert result["sent"] is False and steps == ["bulk"]
    assert not guard.protection_status(project)["blocked"]


def test_reorganize_not_on_original(project):
    result = guard.dispatch("eplan_project_management", lambda **kwargs: None, (), {"type": "REORGANIZE"})
    assert result["sent"] is False and "REORGANIZE" in result["error"]



@pytest.mark.parametrize("name", ["eplan_app_shutdown", "eplan_app_restart"])
def test_no_force_kill(name):
    r = guard.dispatch(name, lambda **kw: {"success": True}, (), {"force": True})
    assert not r["success"] and r["sent"] is False


def test_open_template_not_copied(project, monkeypatch):
    from api.actions import project_live
    monkeypatch.setattr(project_live, "live_open_projects",
                        lambda: dict(success=True, projects=[project], count=1))
    r = guard.dispatch("eplan_scratch_project_create", pytest.fail, (), {"template_project": project})
    assert r["sent"] is False


def test_interrupted_and_marker_on_return(project):
    def modify():
        (Path(project).with_suffix(".edb") / "NeedsDiagnostics.marker").touch()
        return {"success": True}
    assert not guard.dispatch("eplan_live_create_page", modify, (), {})["success"]
    assert guard.protection_status(project)["blocked"]


def test_scratch_restore_incident_not_attributed_to_source(project, monkeypatch):
    monkeypatch.setattr(guard, "run_cycle", lambda *args:
                        dict(success=False, error="Blob index failure", phase="verify"))
    assert not guard.protection_backup(project, "daily")["success"]
    assert not guard.protection_status(project)["blocked"]


def test_automatic_probe_reopens_restore():
    from api.actions import safe_archive
    assert "pass < 2" in safe_archive._RESTORE
    assert "baseline" in safe_archive._RESTORE and "ReadOnly" in safe_archive._RESTORE



def test_pending_or_lost_script_latches(project):
    result = write({"success": True, "state": "running", "run_id": "job"})
    assert result["outcome"] == "unknown"
    assert guard.protection_status(project)["blocked"]


def test_read_timeout_prevents_follow_on_write(project):
    guard.dispatch("eplan_live_3d_spaces", lambda: dict(success=False, timed_out=True), (), {})
    assert write({"success": True})["sent"] is False


def test_interrupted_call_never_replayed(project):
    def crash():
        raise SystemExit()
    with pytest.raises(SystemExit):
        guard.dispatch("eplan_live_create_page", crash, (), {})
    assert guard.protection_status(project)["incident"]["reason"] == "InterruptedOrInProgress"
    assert write({"success": True})["sent"] is False


def test_marker_after_snapshot_prevents_edit(project, monkeypatch):
    def snapshot(*args):
        (Path(project).with_suffix(".edb") / "NeedsDiagnostics.marker").touch()
        return dict(success=True, created=True)
    monkeypatch.setattr(guard, "run_cycle", snapshot)
    assert guard.dispatch("eplan_live_batch", pytest.fail, (), {})["sent"] is False
