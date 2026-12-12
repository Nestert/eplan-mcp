"""Windows protection task contract. No scheduler registration, network or EPLAN."""
import asyncio
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import pytest

from tools import protect_open_projects as task


FIRST = r"D:\Проект 1\Щит.elk"
SECOND = r"D:\Проект 2\Щит.elk"


def test_task_runs_hidden_indefinitely_without_overlapping_or_killing_backups():
    sid = "S-1-5-21-100-200-300-1001"
    root = Path("Example & test")
    xml = ET.fromstring(task.task_xml(sid, root))

    def value(path):
        return xml.findtext(path, namespaces={"": "http://schemas.microsoft.com/windows/2004/02/mit/task"})

    assert value("Principals/Principal/UserId") == sid
    assert value("Principals/Principal/LogonType") == "InteractiveToken"
    assert value("Principals/Principal/RunLevel") == "LeastPrivilege"
    assert value("Triggers/TimeTrigger/Repetition/Interval") == "PT15M"
    assert value("Triggers/TimeTrigger/Repetition/Duration") is None
    assert value("Triggers/TimeTrigger/EndBoundary") is None
    assert value("Settings/MultipleInstancesPolicy") == "IgnoreNew"
    assert value("Settings/ExecutionTimeLimit") == "PT0S"
    assert value("Settings/StopIfGoingOnBatteries") == "false"
    assert value("Actions/Exec/Command") == str(root / ".venv/Scripts/pythonw.exe")
    assert value("Actions/Exec/Arguments") == f'-X utf8 "{root / "python/tools/protect_open_projects.py"}" --run'
    assert value("Actions/Exec/WorkingDirectory") == str(root)


class LocalMcp:
    """Stand-in for a running EPLAN, with a text response as in discovery mode."""

    def __init__(self, projects):
        self.projects = projects
        self.calls = []
        self.status = dict(connected=True, pid=73, is_local=True, port="49152",
                           server_version="2026.0.3", target_version="2026", target_project="")
        self.bad_pin = None
        self.backups = {}

    async def call_tool(self, name, args):
        if name == "eplan_tools_call":
            name, args = args["name"], args["arguments"]
        self.calls.append((name, args))
        if name == "eplan_connect":
            data = dict(success=True, pid=73, target_version="2026")
        elif name == "eplan_ping":
            data = {"alive": True}
        elif name == "eplan_status":
            data = self.status
        elif name == "live_open_projects":
            data = dict(success=True, projects=self.projects, count=len(self.projects),
                        focused_project=r"D:\stale.elk", target_project=None)
        elif name == "live_set_target_project":
            path = args["project_path"]
            self.status["target_project"] = SECOND if self.bad_pin == path else path
            data = dict(success=True, target=path)
        elif name == "protection_backup":
            data = self.backups.get(args["project_path"], dict(success=True, created=True))
        elif name == "eplan_disconnect":
            data = {"success": True}
        else:
            pytest.fail("Unexpected tool " + name)
        return SimpleNamespace(isError=False, content=[SimpleNamespace(text=json.dumps(data))])


@pytest.fixture
def log(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("EPLAN_MCP_PROTECTION_DIR", raising=False)
    return tmp_path / ".eplan-mcp/protection/scheduler.jsonl"


def test_no_eplan_does_not_start_server(log, monkeypatch):
    monkeypatch.setattr(task, "local_pids", lambda: set())
    monkeypatch.setattr(task, "run_server", lambda *_: pytest.fail("Server started"))
    assert task.main(["--run"]) == 0
    assert json.loads(log.read_text(encoding="utf-8"))["state"] == "no_eplan"


def test_one_pin_per_distinct_absolute_open_project(log):
    mcp = LocalMcp([FIRST, FIRST.upper(), SECOND])
    mcp.backups[FIRST] = dict(success=True, skipped=True)
    assert asyncio.run(task.protect(mcp, {73})) == 0
    assert mcp.calls[0] == ("eplan_connect", {"version": "2026"})
    assert [(name, args) for name, args in mcp.calls if not name.startswith("eplan_")] == [
        ("live_open_projects", {}),
        ("live_set_target_project", {"project_path": FIRST}),
        ("protection_backup", {"project_path": FIRST, "reason": "scheduled"}),
        ("live_set_target_project", {"project_path": SECOND}),
        ("protection_backup", {"project_path": SECOND, "reason": "scheduled"}),
    ]
    records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert records[0]["skipped"] and records[1]["created"]


@pytest.mark.parametrize("mismatch", [dict(pid=74), dict(is_local=False), dict(server_version="2027.0.1")])
def test_foreign_process_never_reads_or_backs_up_projects(log, mismatch):
    mcp = LocalMcp([FIRST])
    mcp.status.update(mismatch)
    assert asyncio.run(task.protect(mcp, {73})) == 1
    assert not any(name.startswith("live_") or name == "protection_backup" for name, _ in mcp.calls)


def test_bad_pin_and_invalid_paths_never_reach_backup(log):
    mcp = LocalMcp([FIRST, "relative.elk", r"D:\wrong.edb", SECOND])
    mcp.bad_pin = FIRST
    assert asyncio.run(task.protect(mcp, {73})) == 1
    assert [args["project_path"] for name, args in mcp.calls if name == "protection_backup"] == [SECOND]


def test_project_failure_is_reported_without_logging_sensitive_text_or_stopping_others(log):
    mcp = LocalMcp([FIRST, SECOND])
    mcp.backups[FIRST] = dict(success=False, error="secret1")
    mcp.backups[SECOND] = dict(success=True, verified=True, details="secret2")
    assert asyncio.run(task.protect(mcp, {73})) == 1
    data = log.read_text(encoding="utf-8")
    assert "secret" not in data
    first, second = map(json.loads, data.splitlines())
    assert first["state"] == "failed"
    assert second["verified"]


def test_unexpected_error_is_logged_without_exception_text(log, monkeypatch):
    def fail():
        raise OSError("do not log credentials")

    monkeypatch.setattr(task, "local_pids", fail)
    assert task.main(["--run"]) == 1
    data = log.read_text(encoding="utf-8")
    assert "credentials" not in data
    assert json.loads(data)["state"] == "failed"


@pytest.mark.skipif(not (task.ROOT / ".venv/Scripts/pythonw.exe").exists(), reason="Windows installation required")
def test_headless_venv_stdio_cycle_with_isolated_dummy_server(log, tmp_path):
    server = tmp_path / "Сервер тест.py"
    server.write_text("""
import json
import os
from mcp.server.fastmcp import FastMCP

assert os.environ["EPLAN_MCP_MODE"] == "discovery"
assert "EPLAN_MCP_PROJECT" not in os.environ
assert "EPLAN_MCP_PASSWORD" not in os.environ
assert os.environ["EPLAN_MCP_BACKUP_DIR"] == "my custom backup"
assert os.environ["EPLAN_MCP_SCRATCH"] == "my scratch"
app = FastMCP("test")

@app.tool()
def eplan_connect(version: str) -> str:
    return json.dumps(dict(success=version == "2026", pid=73))

@app.tool()
def eplan_ping() -> str:
    return '{"alive":true}'

@app.tool()
def eplan_status() -> str:
    return json.dumps(dict(connected=True, pid=73, is_local=True, port="49152",
                           target_version="2026", server_version="2026.0.3"))

@app.tool()
def eplan_tools_call(name: str, arguments: dict) -> str:
    assert name == "live_open_projects"
    return json.dumps(dict(success=True, projects=[], count=0))

app.run()
""", encoding="utf-8")
    code = """
import os
from pathlib import Path
import sys
from python.tools import protect_open_projects as task
os.environ["EPLAN_MCP_PROJECT"] = "stale.elk"
os.environ["EPLAN_MCP_PASSWORD"] = "fake"
os.environ["EPLAN_MCP_BACKUP_DIR"] = "my custom backup"
os.environ["EPLAN_MCP_SCRATCH"] = "my scratch"
task.local_pids = lambda: {73}
task.SERVER = Path(sys.argv[1])
raise SystemExit(task.main(["--run"]))
"""
    proc = subprocess.run([str(task.ROOT / ".venv/Scripts/pythonw.exe"), "-X", "utf8",
                           "-c", code, str(server)], cwd=task.ROOT, timeout=40)
    assert proc.returncode == 0
    assert json.loads(log.read_text(encoding="utf-8"))["state"] == "no_projects"


def test_packaged_and_native_clients_share_protection(log, tmp_path, monkeypatch):
    import protection
    for subfolder in ("packaged", "native"):
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / subfolder))
        task.log("probe")
        assert protection._file(tmp_path / "test.elk").parent == log.parent
    assert len(log.read_text().splitlines()) == 2


def test_busy_deferred_without_requesting_project_backup(log):
    class Busy(LocalMcp):
        async def call_tool(self, name, args):
            if name == "eplan_tools_call":
                assert args["name"] == "live_open_projects"
                return SimpleNamespace(isError=False, content=[
                    SimpleNamespace(text='{"success":false,"errorType":"EplanBusy","sent":false}')])
            return await super().call_tool(name, args)
    assert asyncio.run(task.protect(Busy([FIRST]), {73})) == 0
    assert json.loads(log.read_text())["state"] == "deferred"
