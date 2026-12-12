"""Regression tests for cabinet tools and project targeting."""
import pytest
import api.actions as actions
from api.actions import e3d, target
from tool_annotations import TOOL_FLAGS

PATH = r"D:\Шкафы\Пример.elk"


@pytest.fixture(autouse=True)
def pinned(monkeypatch):
    monkeypatch.setattr(target, "_target", PATH)


@pytest.mark.parametrize("fn,args", [
    (e3d.create_installation_space, ("test",)),
    (e3d.insert_3d_macro, ("test", r"D:\x.ema")),
])
def test_legacy_3d_honours_target_and_always_writes_result(monkeypatch, fn, args):
    monkeypatch.setattr(e3d, "_execute_script", lambda src, **kw: src)
    src = fn(*args)
    assert r'D:\\Шкафы\\Пример.elk' in src
    assert 'return;' not in src.split('[Start]')[-1]
    assert 'results["success"] = true;' not in src.split('results["createError"]')[-1] or "createError" not in src


@pytest.mark.parametrize("name,flag", [
    ("live_3d_spaces", "read"), ("live_3d_placements", "read"),
    ("live_3d_views", "read"), ("live_3d_routes", "read"),
    ("live_wire_audit", "read"), ("live_wire_mark", "project"),
    ("live_3d_move", "project"),
])
def test_registered(name, flag):
    assert name in actions.__all__
    assert TOOL_FLAGS["eplan_" + name] == flag


@pytest.mark.parametrize("args", [
    {"project_path": "Пример.elk"}, {"project_path": r"D:\Other\Пример.elk"},
    {"project_path": r"D:\Other\a.edb"}, {"limit": -1}, {"offset": -1},
    {"limit": True}, {"timeout_seconds": float("nan")}, {"space_id": "0;"},
    {"page_prefix": "{{RESULT_PATH}}"},
])
def test_invalid_scope_never_reaches_eplan(monkeypatch, args):
    from api.actions import engineering as eng
    monkeypatch.setattr(eng, "_execute_script", lambda *a, **k: pytest.fail("sent"))
    assert eng.live_wire_audit(**args)["success"] is False


def test_preview_and_guards(monkeypatch):
    from api.actions import engineering as eng
    scripts = []
    def capture(src, **kwargs):
        scripts.append(src)
        return {"success": True, "results": {"success": True, "project_path": PATH}}
    monkeypatch.setattr(eng, "_execute_script", capture)
    assert eng.live_wire_mark("=A/1", "3", "001", "002")["success"]
    assert eng.live_3d_move("1", "2", [1, 2, 3], [2, 3, 4])["success"]
    for src in scripts:
        assert "bool apply = false" in src and "LockObject" in src
        assert "ProjectLinkFilePath" in src
    assert not eng.live_wire_mark("=A/1", "3", "a", "b", apply="false")["success"]
    assert not eng.live_wire_mark("=A/1", "3", "a", "b", apply=True)["success"]
    assert not eng.live_3d_move("1", "2", [0]*3, [1,2,float("inf")])["success"]
    assert len(scripts) == 2
    target.set_target("")
    assert not eng.live_3d_spaces()["success"]


def test_script_timeout_is_a_deadline(monkeypatch):
    import eplan_connection as conn
    from connection import runner
    mgr = conn.EPLANConnectionManager()
    mgr.client = object()
    seen = []
    def capture(fn, seconds, **kw):
        seen.append(seconds)
        return None, True, None
    monkeypatch.setattr(runner, "call_with_timeout", capture)
    mgr._bounded_execute_locked("ExecuteScript /ScriptFile:x", "live_wire_audit", 5)
    assert seen == [5]


def test_timeout_keeps_late_result_paths(monkeypatch, tmp_path):
    from api.actions import scripted
    from pathlib import Path
    class Delayed:
        def execute_action(self, *a, **kw):
            return {"success": False, "errorType": "EplanActionTimeout", "timed_out": True}
    monkeypatch.setattr(scripted, "SCRIPT_DIR", str(tmp_path))
    monkeypatch.setattr(scripted, "RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(scripted, "_get_connected_manager", lambda: (Delayed(), None))
    r = scripted._execute_script("{{RESULT_PATH}}")
    assert r["retry_safe"] is False and r["outcome"] == "unknown"
    assert Path(r["pendingScript"]).exists() and Path(r["pendingResult"]).parent == tmp_path


def test_another_chat_cannot_send_while_a_call_is_pending(monkeypatch):
    import os
    import subprocess
    import sys
    import eplan_connection as conn
    from connection import runner
    if os.name != "nt":
        pytest.skip("Windows named object")
    pid = os.getpid()
    with runner.action_slot(pid) as acquired:
        assert acquired
        result = subprocess.run([sys.executable, "-c",
            "from connection.runner import action_slot\n"
            f"with action_slot({pid}) as acquired: assert not acquired\n"
            f"with action_slot({pid+1000000}) as acquired: assert acquired"],
            cwd=os.path.dirname(os.path.dirname(runner.__file__)))
        assert result.returncode == 0
        mgr = conn.EPLANConnectionManager()
        mgr.client, mgr.pid = object(), pid
        monkeypatch.setattr(mgr, "_watch_pids", lambda: set())
        busy = mgr._bounded_execute_locked("nothing", "test", 2)
        assert busy["errorType"] == "EplanBusy" and busy["sent"] is False
    with runner.action_slot(pid) as acquired:
        assert acquired


def test_ambiguous_or_empty_live_reply_is_not_success(monkeypatch):
    from api.actions import engineering as eng
    for value in ({}, {"success": True, "project_path": "D:/other.elk"}):
        monkeypatch.setattr(eng, "_execute_script", lambda *a, **k: {"success": True, "results": value})
        assert eng.live_3d_spaces()["success"] is False


def test_id_filters_are_strict(monkeypatch):
    from api.actions import engineering as eng
    monkeypatch.setattr(eng, "_execute_script", lambda *a, **k: pytest.fail("sent"))
    assert not eng.live_3d_placements("1", object_id="")["success"]
    assert not eng.live_3d_views("1", page_prefix="{{TARGET_PROJECT}}")["success"]
    assert not eng.live_3d_routes("1", node_id="a")["success"]
    assert not eng.live_3d_routes("1", include_points="false")["success"]
    assert not eng.live_wire_mark(None, "1", "", "x")["success"]
    assert not eng.live_3d_move("1","1",[0,0,0],[1,2,3],apply=True,allow_real_project="true")["success"]


def test_slot_identifies_an_explicit_local_interface_only(monkeypatch):
    import process_control
    from connection import manager
    monkeypatch.setattr(process_control, "tcp_listeners", lambda: [
        ("192.0.2.1", 49152, 100), ("192.0.2.2", 49152, 200)])
    monkeypatch.setattr(manager, "pid_alive", lambda pid: pid == 100)
    assert manager._interface_pid("192.0.2.1", "49152") == 100
    assert manager._interface_pid("192.0.2.2", "49152") is None
    assert manager._interface_pid("192.0.2.3", "49152") is None


def test_edit_flags_are_strict_in_discovery(monkeypatch):
    from api.actions import engineering as eng
    from mcp.server.fastmcp.utilities.func_metadata import func_metadata
    from pydantic import ValidationError
    metadata = func_metadata(eng.live_wire_mark)
    with pytest.raises(ValidationError):
        metadata.arg_model.model_validate(dict(page="+A/1", connection_id="1", expected_mark="0",
                                               new_mark="9", apply="true", allow_real_project=1))


def test_legacy_3d_cannot_fall_back_to_gui(monkeypatch):
    target.set_target("")
    monkeypatch.setattr(e3d, "_execute_script", lambda *a, **k: pytest.fail("sent to GUI focus"))
    assert not e3d.create_installation_space("A")["success"]
    assert not e3d.insert_3d_macro("B", "D:/sample.ema")["success"]
