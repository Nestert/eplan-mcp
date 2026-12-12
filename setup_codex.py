"""Install or update the local stdio server and the three EPLAN Codex skills on Windows."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parent
PYTHON = ROOT / ".venv/Scripts/python.exe"
SERVER = ROOT / "python/mcp_server/server.py"
SKILLS = ("eplan", "eplan-pro-panel", "eplan-reports")
BEGIN = "<!-- eplan-mcp:begin -->"
END = "<!-- eplan-mcp:end -->"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def check_registration(home):
    config = home / "config.toml"
    if not config.exists():
        return False
    settings = tomllib.loads(config.read_text(encoding="utf-8-sig"))
    old = settings.get("mcp_servers", {}).get("eplan")
    if old is None:
        return False
    if (Path(old.get("command", "")) != PYTHON or old.get("args") != [str(SERVER)]
            or old.get("env", {}).get("EPLAN_MCP_MODE") != "discovery" or not old.get("enabled", True)):
        raise SystemExit("Existing MCP 'eplan' has a different configuration. Review 'codex mcp get eplan' first.")
    return True


def install_profile(home):
    state = home / "eplan-mcp-install.json"
    previous = json.loads(state.read_text(encoding="utf8")) if state.exists() else {}
    files = {}
    for skill in SKILLS:
        for rel in ("SKILL.md", "agents/openai.yaml"):
            key = f"skills/{skill}/{rel}"
            files[key] = (ROOT/key).read_bytes()
    helper = "skills/eplan/scripts/check_e3.py"
    files[helper] = (ROOT/helper).read_bytes()
    files["skills/eplan/scripts/server-root.txt"] = str(ROOT).encode("utf8")

    for key, new in files.items():
        path = home / key
        if not path.resolve().is_relative_to(home.resolve()):
            raise SystemExit(f"Profile path points outside CODEX_HOME: {path}")
        if path.exists():
            content = path.read_bytes()
            if content != new and digest(content) != previous.get(key):
                raise SystemExit(f"Local skill differs. Back up and reconcile first: {path}")

    instructions = home / "AGENTS.md"
    raw = instructions.read_bytes() if instructions.exists() else b""
    text = raw.decode("utf8")
    nl = "\r\n" if "\r\n" in text else "\n"
    rules = (ROOT/"rules/eplan.md").read_text(encoding="utf-8-sig").strip().replace("\n", nl)
    block = BEGIN + nl + rules + nl + END
    if BEGIN in text or END in text:
        if text.count(BEGIN) != 1 or text.count(END) != 1 or text.index(BEGIN) >= text.index(END):
            raise SystemExit(f"Invalid EPLAN section markers in {instructions}")
        start, stop = text.index(BEGIN), text.index(END) + len(END)
        old = text[start:stop]
        if old != block and previous.get("rules") != digest(old.encode("utf8")):
            raise SystemExit(f"Local EPLAN rules differ. Reconcile first: {instructions}")
        text = text[:start] + block + text[stop:]
    elif "## Работа с EPLAN" in text:
        raise SystemExit(f"Existing unmanaged EPLAN rules in {instructions}. Reconcile first.")
    else:
        text += (nl * 2 if text else "") + block + nl
    manifest = {key: digest(data) for key, data in files.items()}
    manifest["rules"] = digest(block.encode("utf8"))
    for key, data in files.items():
        write_atomic(home/key, data)
    if raw != text.encode("utf8"):
        write_atomic(instructions, text.encode("utf8"))
    write_atomic(state, json.dumps(manifest, indent=2).encode("utf8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server-only", action="store_true", help="Install dependencies without touching Codex")
    parser.add_argument("--schedule", action="store_true", help="Install per-user Windows protection task")
    args = parser.parse_args()
    if os.name != "nt" or sys.maxsize <= 2**32:
        raise SystemExit("Use Windows and 64-bit Python 3.12.")
    home = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex").resolve()
    if not args.server_only:
        codex = shutil.which("codex")
        if not codex:
            raise SystemExit("Codex CLI not on PATH. Install it or use --server-only.")
        configured = check_registration(home)
    if not PYTHON.is_file():
        subprocess.run([sys.executable, "-m", "venv", str(ROOT/".venv")], check=True)
    subprocess.run([str(PYTHON), "-m", "pip", "install", "-r",
                    str(SERVER.parent/"requirements.txt")], check=True)
    subprocess.run([str(PYTHON), "-m", "pip", "check"], check=True)
    if not args.server_only:
        install_profile(home)
        if not configured:
            subprocess.run([codex, "mcp", "add", "eplan", "--env", "EPLAN_MCP_MODE=discovery",
                            "--", str(PYTHON), str(SERVER)], env={**os.environ, "CODEX_HOME": str(home)}, check=True)
        if not check_registration(home):
            raise SystemExit("Registration not confirmed. Check 'codex mcp get eplan'.")
        print(f"Codex profile updated: {home}. Start a new session.")
    if args.schedule:
        subprocess.run([str(PYTHON), str(ROOT/"python/tools/protect_open_projects.py"), "--install"], check=True)
    print(f"Server: {PYTHON} {SERVER}")


if __name__ == "__main__":
    main()
