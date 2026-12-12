"""Schedule protection of open EPLAN 2026 projects in this Windows user's session."""
import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path, PureWindowsPath
import subprocess
import sys
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "python/mcp_server/server.py"
VERSION = "2026"


def task_xml(sid, root):
    """One time trigger with indefinite repetition, even across battery changes."""
    start = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat(timespec="seconds")
    pythonw = escape(str(root / ".venv/Scripts/pythonw.exe"))
    script = escape(str(root / "python/tools/protect_open_projects.py"))
    return f"""<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Check open EPLAN projects for scheduled protection.</Description></RegistrationInfo>
  <Triggers><TimeTrigger>
    <Repetition><Interval>PT15M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
    <StartBoundary>{start}</StartBoundary><Enabled>true</Enabled>
  </TimeTrigger></Triggers>
  <Principals><Principal id="User">
    <UserId>{sid}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel>
  </Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
  </Settings>
  <Actions Context="User"><Exec>
    <Command>{pythonw}</Command><Arguments>-X utf8 "{script}" --run</Arguments>
    <WorkingDirectory>{escape(str(root))}</WorkingDirectory>
  </Exec></Actions>
</Task>"""


def configure(install):
    import win32api
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
    try:
        user = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        token.Close()
    sid = win32security.ConvertSidToStringSid(user)
    name = "EPLAN-MCP-Protection-" + sid
    env = dict(os.environ, PROTECTION_TASK_NAME=name)
    if install:
        for path in (SERVER, ROOT / ".venv/Scripts/pythonw.exe", ROOT / ".venv/Scripts/python.exe"):
            if not path.is_file():
                raise FileNotFoundError(path)
        env["PROTECTION_TASK_XML"] = task_xml(sid, ROOT)
        command = r"Register-ScheduledTask -TaskPath '\' -TaskName $env:PROTECTION_TASK_NAME -Xml $env:PROTECTION_TASK_XML -Force"
    else:
        command = r"Unregister-ScheduledTask -TaskPath '\' -TaskName $env:PROTECTION_TASK_NAME -Confirm:$false"
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'\n" + command], env=env, check=True)


def local_pids():
    """Only EPLAN instances in the scheduler user's interactive session."""
    import win32ts

    sys.path.insert(0, str(SERVER.parent))
    from process_control import process_ids

    session = win32ts.ProcessIdToSessionId(os.getpid())
    return {pid for pid in process_ids("EPLAN.exe") if win32ts.ProcessIdToSessionId(pid) == session}


def log(state, **fields):
    modules = str(ROOT / "python/mcp_server")
    if modules not in sys.path:
        sys.path.insert(0, modules)
    from protection import protection_directory
    directory = protection_directory()
    record = dict(time=datetime.now(timezone.utc).isoformat(timespec="seconds"), state=state, **fields)
    with (directory / "scheduler.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")


class ToolFailure(RuntimeError):
    """Only constructed with an allowlisted diagnostic, never raw action output."""


def failure_code(exc):
    return str(exc) if isinstance(exc, ToolFailure) else type(exc).__name__


async def protect(session, pids):
    async def call(name, /, **arguments):
        raw = await session.call_tool(name, arguments)
        if raw.isError:
            raise RuntimeError(name)
        data = json.loads(raw.content[0].text)
        if not isinstance(data, dict) or data.get("success") is False:
            code = data.get("errorType") if isinstance(data, dict) else None
            if code in {"ProtectionBlocked", "EplanBusy", "EplanActionTimeout", "EplanBlockedByDialog",
                        "UnknownOutcome", "ProjectIntegrity"}:
                raise ToolFailure(code)
            raise RuntimeError(name)
        return data

    async def tool(name, **arguments):
        data = await call("eplan_tools_call", name=name, arguments=arguments)
        if data.get("success") is not True:
            raise RuntimeError(name)
        return data

    async def check_status(pid, project=None):
        status = await call("eplan_status")
        if (not status.get("connected") or not status.get("is_local") or status.get("pid") != pid
                or status.get("target_version") != VERSION
                or str(status.get("server_version")).split(".")[0] != VERSION
                or (project and PureWindowsPath(status.get("target_project") or "") != project)):
            raise RuntimeError("unexpected EPLAN target")

    stage = "connect"
    try:
        connection = await call("eplan_connect", version=VERSION)
        pid = connection.get("pid")
        if pid not in pids or not (await call("eplan_ping")).get("alive"):
            raise RuntimeError("EPLAN unavailable")
        stage = "status"
        await check_status(pid)
        stage = "list"
        opened = await tool("live_open_projects")
        projects = opened["projects"]
        if not isinstance(projects, list) or len(projects) != opened.get("count"):
            raise ValueError("incomplete project list")
    except Exception as exc:
        if failure_code(exc) == "EplanBusy":
            log("deferred", stage=stage, error="EplanBusy")
            return 0
        log("failed", stage=stage, error=failure_code(exc))
        return 1

    if not projects:
        log("no_projects", pid=pid)
    seen = set()
    failed = False
    for path in projects:
        project = PureWindowsPath(path) if isinstance(path, str) else None
        if not project or not project.is_absolute() or project.suffix.lower() != ".elk":
            log("failed", stage="invalid_path", pid=pid)
            failed = True
            continue
        if project in seen:
            continue
        seen.add(project)
        stage = "pin"
        try:
            pin = await tool("live_set_target_project", project_path=path)
            if PureWindowsPath(pin["target"]) != project:
                raise RuntimeError("unexpected pin")
            await check_status(pid, project)
            stage = "backup"
            result = await tool("protection_backup", project_path=path, reason="scheduled")
            flags = {key: bool(result.get(key)) for key in ("skipped", "created", "verified", "copied")}
            log("checked", pid=pid, project=path, **flags)
        except Exception as exc:
            log("failed", stage=stage, pid=pid, project=path, error=failure_code(exc))
            failed = True
    return int(failed)


async def run_server(pids):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    # Keep the MCP SDK's restricted environment. The worker needs the same
    # storage policy as the interactive server, without stale project pins.
    keys = ("EPLAN_PLATFORM_ROOT", "EPLAN_MCP_PROTECTION_DIR", "EPLAN_MCP_BACKUP_DIR",
            "EPLAN_MCP_SECONDARY_DIR", "EPLAN_MCP_ARCHIVE_MIN_FREE_GIB",
            "EPLAN_MCP_SCRATCH", "EPLAN_MCP_LOG_DIR", "WINDIR", "ProgramFiles")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    params = StdioServerParameters(
        command=str(ROOT / ".venv/Scripts/python.exe"), args=[str(SERVER)], cwd=str(ROOT),
        env=dict(env, EPLAN_MCP_MODE="discovery", PYTHONUTF8="1"),
    )
    # pythonw.exe has no console stderr. Never put raw tool output into the status log.
    with open(os.devnull, "w") as sink:
        async with stdio_client(params, errlog=sink) as streams, ClientSession(*streams) as session:
            await session.initialize()
            return await protect(session, pids)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    for flag in ("install", "remove", "run"):
        mode.add_argument("--" + flag, action="store_true")
    args = parser.parse_args(argv)
    if not args.run:
        configure(args.install)
        return 0
    try:
        pids = local_pids()
        if not pids:
            log("no_eplan")
            return 0
        return asyncio.run(run_server(pids))
    except Exception as exc:
        log("failed", stage="runner", error=failure_code(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
