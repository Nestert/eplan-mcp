"""Codex profile installation tests. No real profile, EPLAN or network."""
import importlib.util
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("setup_codex", ROOT / "setup_codex.py")
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


def test_install_twice_preserves_other_rules(tmp_path):
    home = tmp_path / "Codex home"
    home.mkdir()
    instructions = home / "AGENTS.md"
    instructions.write_text("Мои правила\n", encoding="utf-8")
    setup.install_profile(home)
    once = instructions.read_bytes()
    setup.install_profile(home)
    assert instructions.read_bytes() == once
    assert instructions.read_text(encoding="utf-8").startswith("Мои правила")
    assert instructions.read_text(encoding="utf-8").count(setup.BEGIN) == 1
    for skill in setup.SKILLS:
        assert (home/"skills"/skill/"SKILL.md").is_file()
    assert (home/"skills/eplan/scripts/server-root.txt").read_text(encoding="utf8").strip() == str(ROOT)


def test_no_silent_overwrite(tmp_path):
    setup.install_profile(tmp_path)
    custom = tmp_path / "skills/eplan/SKILL.md"
    custom.write_text("custom", encoding="utf8")
    with pytest.raises(SystemExit):
        setup.install_profile(tmp_path)
    assert custom.read_text(encoding="utf8") == "custom"


def test_preexisting_server(tmp_path):
    (tmp_path/"config.toml").write_text('[mcp_servers.eplan]\ncommand="other"\n', encoding="utf-8")
    with pytest.raises(SystemExit):
        setup.check_registration(tmp_path)


def test_broken_marker(tmp_path):
    path = tmp_path/"AGENTS.md"
    path.write_text(setup.BEGIN, encoding="utf8")
    with pytest.raises(SystemExit):
        setup.install_profile(tmp_path)
    assert path.read_text(encoding="utf8") == setup.BEGIN
