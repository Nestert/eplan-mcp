"""Offline archive tests. Only EPLAN, disk identity and free space are simulated."""
import hashlib
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import archive_versions as versions


START = datetime(2026, 1, 5, 15)
BASELINE = dict(pages=5, functions=8, connections=2, spaces=1, routes=2)


@pytest.fixture
def vault(tmp_path, monkeypatch):
    project = tmp_path / "Source.elk"
    project.touch()
    primary, secondary = tmp_path / "primary", tmp_path / "secondary"
    api = SimpleNamespace()

    def create(project_path, archive_path):
        assert project_path == str(project)
        with Path(archive_path).open("xb") as output:
            output.write(Path(archive_path).name.encode())
        return {"success": True, "baseline": BASELINE}

    def verify(project_path, archive_path, baseline):
        assert project_path == str(project)
        assert Path(archive_path).read_bytes() == Path(archive_path).name.encode()
        assert baseline == BASELINE
        return {"success": True, "closed": True}

    api.create_archive, api.verify_archive = create, verify
    monkeypatch.setattr(versions, "_native", lambda: api)
    monkeypatch.setattr(versions, "_disk_number", lambda path: int(secondary in path.parents))
    monkeypatch.setattr(versions.shutil, "disk_usage", lambda path: SimpleNamespace(free=50 << 30))
    monkeypatch.delenv("EPLAN_MCP_ARCHIVE_MIN_FREE_GIB", raising=False)

    def run(reason="scheduled", minutes=0, mirror=secondary):
        return versions.run_cycle(str(project), str(primary), str(mirror) if mirror else None,
                                  reason, now=START + timedelta(minutes=minutes))

    return SimpleNamespace(run=run, api=api, primary=primary, secondary=secondary, project=project,
                           status=lambda: versions.archive_status(str(project), str(primary)))


def test_bulk_always_creates_unique_archive_even_with_same_timestamp(vault):
    vault.api.verify_archive = lambda *_: pytest.fail("bulk must not restore")
    first = vault.run("bulk")
    second = vault.run("bulk")
    assert first["success"] and second["success"]
    one, two = (Path(item["archive_path"]) for item in [first, second])
    assert one != two and one.suffix == two.suffix == ".zw1"
    assert one.read_bytes() == one.name.encode()
    assert vault.status()["latest"]["sha256"] == hashlib.sha256(two.read_bytes()).hexdigest()
    assert vault.status()["last_verified"] is None and not vault.secondary.exists()


def test_isolates_same_named_projects_and_status_is_read_only(vault):
    assert vault.status()["latest"] is None and not vault.primary.exists()
    assert vault.run("bulk")["success"] and vault.status()["latest"]
    other = vault.project.parent / "other" / vault.project.name
    assert versions.archive_status(str(other), str(vault.primary))["latest"] is None


def test_scheduled_cadence_and_evening_full_backup(vault):
    first = vault.run()
    assert first["success"] and first["verified"] and first["copied"]
    assert not vault.run(minutes=119)["created"]
    second = vault.run(minutes=120)
    assert second["created"] and not second["verified"] and not second["copied"]
    evening = vault.run(minutes=180)
    assert evening["created"] and evening["verified"] and not evening["copied"]
    assert not vault.run(minutes=181)["created"]
    assert vault.run(minutes=300)["created"]
    assert vault.run(minutes=1440)["verified"]
    assert vault.run(minutes=7 * 1440)["copied"]
    assert len(list(vault.secondary.rglob("*.zw1"))) == 2


def test_daily_forces_backup_and_restore_without_secondary(vault):
    assert vault.run("daily", mirror=None)["verified"]
    result = vault.run("daily", mirror=None)
    assert result["success"] and result["created"] and result["verified"]
    assert not result["copied"]
    assert not vault.run("weekly", mirror=None)["success"]


def test_verify_reuses_existing_archive_and_creates_missing(vault):
    result = vault.run("verify")
    assert result["success"] and result["created"] and result["verified"]
    again = vault.run("verify")
    assert again["verified"] and not again["created"]
    Path(result["archive_path"]).unlink()
    assert vault.run("verify")["created"]


def test_bad_restore_preserves_known_good_and_limits_scheduled_retries(vault):
    previous = vault.run()
    vault.api.verify_archive = lambda *_: {"success": False, "error": "model mismatch"}
    bad = vault.run(minutes=180)
    assert not bad["success"] and "mismatch" in bad["error"]
    assert vault.status()["last_verified"] == previous["last_verified"]
    assert not vault.run(minutes=181)["created"]
    assert len(list(vault.primary.rglob("*.zw1"))) == 2
    copy = vault.run("weekly", 182)
    assert copy["success"] and copy["last_copy"]["sha256"] == previous["latest"]["sha256"]
    assert len(list(vault.secondary.rglob("*.zw1"))) == 2


def test_native_unknown_is_preserved_for_caller(vault):
    vault.api.create_archive = lambda *_: dict(success=False, error="timeout", outcome="unknown",
                                               pendingResult="token")
    failed = vault.run("bulk")
    assert not failed["success"] and failed["outcome"] == "unknown"
    assert vault.status()["last_failure"]["pendingResult"] == "token"


def test_tampered_version_cannot_be_verified_or_replicated(vault):
    result = vault.run("daily")
    Path(result["archive_path"]).write_bytes(b"corrupt")
    vault.api.verify_archive = lambda *_: pytest.fail("must validate digest before restore")
    assert not vault.run("verify")["success"]
    assert not vault.run("weekly")["success"]
    assert not list(vault.secondary.rglob("*.zw1"))


@pytest.mark.parametrize("disk", [1, None])
def test_same_or_unknown_disk_fails_closed(vault, monkeypatch, disk):
    monkeypatch.setattr(versions, "_disk_number", lambda _: disk)
    result = vault.run("weekly")
    assert not result["success"] and "disk" in result["error"].lower()
    assert not list(vault.secondary.rglob("*.zw1"))


def test_free_space_guard_before_backup_and_copy(vault, monkeypatch):
    monkeypatch.setenv("EPLAN_MCP_ARCHIVE_MIN_FREE_GIB", "51")
    assert not vault.run("bulk")["success"]
    assert not list(vault.primary.rglob("*.zw1"))
    monkeypatch.delenv("EPLAN_MCP_ARCHIVE_MIN_FREE_GIB")
    assert vault.run("daily")["success"]
    monkeypatch.setenv("EPLAN_MCP_ARCHIVE_MIN_FREE_GIB", "50")
    assert not vault.run("weekly")["success"]
    assert not list(vault.secondary.rglob("*.zw1"))


def test_copy_digest_checked_before_publishing(vault, monkeypatch):
    monkeypatch.setattr(versions.shutil, "copyfileobj", lambda src, dst: dst.write(b"bad"))
    result = vault.run("weekly")
    assert result["verified"] and not result["success"] and vault.status()["last_copy"] is None
    assert not list(vault.secondary.rglob("*.zw1"))


def test_protects_project_database_and_rejects_relative_roots(vault):
    assert vault.run("bulk")["success"]
    for root in ["relative", str(vault.project.with_suffix(".edb") / "archive")]:
        result = versions.run_cycle(str(vault.project), root, None, "bulk")
        assert not result["success"]
    assert not vault.project.with_suffix(".edb").exists()


@pytest.mark.parametrize("error", [dict(errorType="EplanActionTimeout"), dict(timed_out=True)])
def test_native_timeout_is_uncertain_even_without_explicit_outcome(vault, error):
    vault.api.create_archive = lambda *_: dict(success=False, **error)
    result = vault.run("bulk")
    assert not result["success"] and result["outcome"] == "unknown"


def test_error_on_source_must_reach_integrity_guard(vault):
    vault.api.create_archive = lambda *_: dict(success=False, errorType="ProjectIntegrity")
    result = vault.run("bulk")
    assert not result["success"] and result["errorType"] == "ProjectIntegrity"


def test_copy_retry_delay_never_skips_primary_evening_backup(vault, monkeypatch):
    monkeypatch.setattr(versions, "_disk_number", lambda _: 7)
    first = vault.run(minutes=165)
    assert first["created"] and not first["copied"] and not first["success"]
    evening = vault.run(minutes=180)
    assert evening["created"] and evening["verified"]
    assert not evening["copied"] and not evening["success"] and evening["skipped"] == "retry_delay"


def test_copy_after_missing_verified_archive_uses_fresh_verified_file(vault):
    original = vault.run()
    Path(original["archive_path"]).unlink()
    fresh = vault.run(minutes=15)
    assert fresh["created"] and fresh["verified"] and fresh["success"]
    assert vault.run("weekly")["last_copy"]["sha256"] == fresh["latest"]["sha256"]


def test_restore_failure_identifies_scratch_without_claiming_source_corruption(vault):
    vault.api.verify_archive = lambda *_: dict(success=False, error="NeedsDiagnostics.marker",
                                               scratch_path="scratch/clone.elk")
    result = vault.run("daily")
    assert not result["success"] and result["phase"] == "verify"
    assert not result.get("outcome")
    assert vault.status()["last_failure"]["scratch_path"] == "scratch/clone.elk"
    assert vault.status()["last_verified"] is None


def test_unchanged_source_cannot_publish_corrupted_copy_as_verified(vault):
    assert vault.run()["success"]
    assert vault.run("bulk")["success"]
    previous = vault.status()["last_verified"]

    def change_during_restore(project, archive, baseline):
        Path(archive).write_bytes(b"changed after restore")
        return {"success": True}

    vault.api.verify_archive = change_during_restore
    result = vault.run("verify")
    assert not result["success"] and vault.status()["last_verified"] == previous


def test_unreadable_state_stops_silently_losing_history(vault):
    assert vault.run()["success"]
    state = next(vault.primary.rglob("state.json"))
    state.write_bytes(b"{")
    assert not vault.status()["success"]
    assert not vault.run("bulk")["success"]
    assert state.read_bytes() == b"{" and len(list(vault.primary.rglob("*.zw1"))) == 1
