"""Offline tests at the native EPLAN script boundary."""
from pathlib import Path

import pytest

from api.actions import fixtures, target

COUNTS = dict(pages=11, functions=50, connections=7, spaces=1, routes=4)


@pytest.fixture
def case(tmp_path, monkeypatch):
    from api.actions import safe_archive as api

    project = tmp_path / "Шкаф.elk"
    project.touch()
    project.with_suffix(".edb").mkdir()
    archive = tmp_path / "snapshot.zw1"
    monkeypatch.setattr(fixtures, "SCRATCH_ROOT", str(tmp_path / "scratch"))
    monkeypatch.setattr(target, "_target", str(project))
    monkeypatch.setattr(api, "_execute_script", lambda *a, **kw: pytest.fail("Unexpected EPLAN call"))
    return api, str(project), str(archive)


@pytest.mark.parametrize("problem", ["missing_pin", "different_pin", "relative", "wrong_type",
                                     "existing", "placeholder", "diagnostics", "inside_db"])
def test_refuse_unsafe_backup_before_dispatch(case, problem):
    api, project, archive = case
    if problem == "missing_pin":
        target.set_target("")
    elif problem == "different_pin":
        target.set_target(str(Path(project).parent / "other" / Path(project).name))
    elif problem == "relative":
        archive = "relative.zw1"
    elif problem == "wrong_type":
        archive += ".zip"
    elif problem == "existing":
        Path(archive).write_bytes(b"existing")
    elif problem == "placeholder":
        archive = str(Path(archive).with_name("{{RESULT_PATH}}.zw1"))
    elif problem == "inside_db":
        archive = str(Path(project).with_suffix(".edb") / "file.zw1")
    else:
        (Path(project).with_suffix(".edb") / "NeedsDiagnostics.marker").touch()
    assert api.create_archive(project, archive)["success"] is False


@pytest.mark.parametrize("problem", [None, "wrong_source", "empty", "race", "bad_counts", "timeout"])
def test_only_publish_a_confirmed_new_snapshot(case, monkeypatch, problem):
    api, project, archive = case

    def send(script, **kwargs):
        stage, = [p for p in Path(archive).parent.iterdir() if p.is_dir() and p.suffix != ".edb"]
        assert "MakeBackup" in script and '"All"' in script
        assert "false, true, true, false" in script
        (stage / "project.zw1").write_bytes(b"" if problem == "empty" else b"native")
        if problem == "race":
            Path(archive).write_bytes(b"another writer")
        if problem == "timeout":
            return {"success": False, "outcome": "unknown", "pendingResult": "later"}
        return {"success": True, "results": {
            "success": True, "project_path": "other.elk" if problem == "wrong_source" else project,
            "baseline": {} if problem == "bad_counts" else COUNTS}}

    monkeypatch.setattr(api, "_execute_script", send)
    result = api.create_archive(project, archive)
    assert result["success"] is (problem is None), result
    if not problem:
        assert result["baseline"] == COUNTS
        assert Path(archive).read_bytes() == b"native"
    elif problem == "race":
        assert Path(archive).read_bytes() == b"another writer"
    else:
        assert not Path(archive).exists()
        if problem == "timeout":
            assert result["pendingResult"] == "later" and result["outcome"] == "unknown"
            assert Path(result["staging_path"]).is_file()


@pytest.mark.parametrize("problem", [None, "wrong_clone", "mismatch", "still_open", "marker", "timeout"])
def test_discard_only_our_verified_closed_clone(case, monkeypatch, problem):
    api, project, archive = case
    monkeypatch.setattr(api.archive_versions, "_space", lambda folder, size: None)
    Path(archive).write_bytes(b"native")
    root = Path(fixtures.SCRATCH_ROOT)
    root.mkdir()
    other = root / "existing.elk"
    other.touch()
    clones = []

    def send(script, **kwargs):
        folder, = [p for p in root.iterdir() if p.is_dir()]
        assert not list(folder.iterdir())
        clone = folder / (folder.name + ".elk")
        assert clone.name in script
        clone.touch()
        db = clone.with_suffix(".edb")
        db.mkdir()
        clones.append(clone)
        if problem == "marker":
            (db / "NeedsDiagnostics.marker").touch()
        if problem == "timeout":
            return {"success": False, "outcome": "unknown", "pendingResult": "later"}
        return {"success": True, "results": {
            "success": True, "project_path": project, "closed": problem != "still_open",
            "restored_path": str(other if problem == "wrong_clone" else clone),
            "baseline": dict(COUNTS, routes=0) if problem == "mismatch" else COUNTS}}

    monkeypatch.setattr(api, "_execute_script", send)
    result = api.verify_archive(project, archive, COUNTS)
    assert result["success"] is (problem is None), result
    assert Path(project).exists() and other.exists() and Path(archive).exists()
    assert target.get() == project
    clone, = clones
    assert clone.exists() is bool(problem)
    if not problem:
        assert not clone.parent.exists() and result["closed"] is True
    elif problem == "timeout":
        assert result["pendingResult"] == "later"


def test_low_scratch_space_prevents_restore(case, monkeypatch):
    api, project, archive = case
    Path(archive).write_bytes(b"native")
    monkeypatch.setenv("EPLAN_MCP_ARCHIVE_MIN_FREE_GIB", "99999999")
    assert api.verify_archive(project, archive, COUNTS)["success"] is False


@pytest.mark.parametrize("baseline", [None, {}, dict(COUNTS, spaces=True), dict(COUNTS, pages=-1)])
def test_invalid_baseline_refuses_restore(case, baseline):
    api, project, archive = case
    Path(archive).write_bytes(b"native")
    assert api.verify_archive(project, archive, baseline)["success"] is False


def test_transport_diagnostic_reaches_version_log(case, monkeypatch):
    api, project, archive = case

    def send(*args, **kwargs):
        return {"success": False, "message": "EPLAN modal dialog", "errorType": "EplanBusy"}

    monkeypatch.setattr(api, "_execute_script", send)
    result = api.create_archive(project, archive)
    assert "EPLAN modal dialog" in result["error"]
    assert not Path(archive).exists()


def test_source_marker_is_a_typed_integrity_error(case):
    api, project, archive = case
    (Path(project).with_suffix(".edb") / "NeedsDiagnostics.marker").touch()
    result = api.create_archive(project, archive)
    assert result["errorType"] == "ProjectIntegrity"


def test_native_integrity_message_overrides_nominal_success(case, monkeypatch):
    api, project, archive = case

    def send(script, **kwargs):
        folder, = Path(archive).parent.glob("backup_*")
        (folder / "project.zw1").write_bytes(b"damaged")
        return {"success": True, "eplanMessages": ["Blob index corrupted"],
                "results": {"success": True, "project_path": project, "baseline": COUNTS}}

    monkeypatch.setattr(api, "_execute_script", send)
    result = api.create_archive(project, archive)
    assert result["success"] is False and result["errorType"] == "ProjectIntegrity"
    assert not Path(archive).exists()
