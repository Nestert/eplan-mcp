"""No EPLAN process or network required."""
from types import SimpleNamespace

import pytest

from api.actions import help_reference as help_api


@pytest.fixture
def docs(tmp_path, monkeypatch):
    manager = SimpleNamespace(connected=True, server_version="2026.0.3.25794", target_version="2026")
    monkeypatch.setattr(help_api, "get_manager", lambda: manager)
    install = dict(bin=str(tmp_path), version="2026", full_version="2026.0.3")
    monkeypatch.setattr(help_api, "detect_installed_versions", lambda: [install])
    (tmp_path / "Eplan.EplApi.HEServicesu.xml").write_text("""
    <doc><members>
    <member name="M:Eplan.EplApi.HEServices.ConnectionService3D.Other(RouteConnections)"/>
    <member name="T:Eplan.EplApi.HEServices.ConnectionService"><summary>Other type</summary></member>
    <member name="M:Eplan.EplApi.HEServices.ConnectionService3D.RouteConnections(System.String)">
      <summary>Route using <see cref="T:RoutingType"/> here</summary>
      <param name="mode">How to route</param>
      <exception cref="T:Invalid">Bad mode</exception>
    </member>
    <member name="M:Eplan.EplApi.HEServices.ConnectionService3D.RouteConnections(List)">
      <summary>Several connections</summary>
    </member>
    </members></doc>""", encoding="utf8")
    return manager


def test_russian_help_and_local_evidence(docs):
    r = help_api.help_lookup("трассировка проводов")
    assert r["success"] and r["version"] == "2026"
    assert r["server_version"] == docs.server_version
    assert any(t["url"].endswith("/routinggui_h_verlegen.htm") for t in r["topics"])
    assert "RouteConnections" in r["api"][0]["member"]
    assert r["api"][0]["file"].endswith("HEServicesu.xml")


def test_precise_overloads(docs):
    first = help_api.help_lookup("ConnectionService3D.RouteConnections", limit=1)
    second = help_api.help_lookup("ConnectionService3D.RouteConnections", limit=1, offset=1)
    assert first["api_total"] == 2 and first["next_offset"] == 1
    assert first["api"] != second["api"] and second["next_offset"] is None
    data = str(first["api"] + second["api"])
    assert "Bad mode" in data and "How to route" in data and "RoutingType" in data


def test_version_mismatch_never_uses_another_release(docs):
    assert not help_api.help_lookup("RouteConnections", version="2025")["success"]
    docs.server_version = "2025.0.1"
    r = help_api.help_lookup("RouteConnections")
    assert not r["success"] and not r.get("api") and not r.get("topics")
    docs.server_version = "2026.0.1"
    r = help_api.help_lookup("RouteConnections")
    assert not r.get("api") and r["api_version"] is None
    assert any("differs" in w for w in r["warnings"])


def test_disconnected_ambiguous_version(docs, monkeypatch):
    docs.connected = False
    docs.target_version = None
    monkeypatch.setattr(help_api, "detect_installed_versions", lambda: [
        dict(version=v, full_version=v, bin=".") for v in ("2025", "2026")])
    assert not help_api.help_lookup("монтаж")["success"]
    assert help_api.help_lookup("изделия", version="2026")["topics"]


def test_no_guess_and_malformed_xml(docs, tmp_path):
    (tmp_path / "Eplan.EplApi.Baseu.xml").write_text("<bad>")
    r = help_api.help_lookup("noSuchMethod")
    assert not r["success"] and not r["topics"] and not r["api"] and r["warnings"]
    assert not help_api.help_lookup("  ")["success"]
    assert not help_api.help_lookup("route", limit=-1)["success"]
    assert not help_api.help_lookup("device", version="../../file")["success"]


@pytest.mark.parametrize("topic", ["ОУ", "Э3", "STEP", "монтажная панель", "отчёты",
                                   "маркировка", "клеммы", "потенциалы", "модельный вид",
                                   "резервная копия", "восстановление", "live_3d_route_wires"])
def test_topic_links_are_fixed_official_urls(docs, topic):
    results = help_api.help_lookup(topic)["topics"]
    assert results and all(t["url"].startswith(
        "https://www.eplan.help/en-us/Infoportal/Content/Plattform/2026/Content/htm/") for t in results)


def test_domain_meaning_beats_coincidental_matches(docs, tmp_path):
    (tmp_path / "Eplan.EplApi.Baseu.xml").write_text("""
    <doc><members>
    <member name="M:Eplan.EplApi.Base.Progress.Step(System.Int32)" />
    <member name="M:Eplan.EplApi.HEServices.Import3D.STEP(System.String)" />
    <member name="T:Eplan.EplApi.HEServices.Placement3DService" />
    </members></doc>""")
    assert "Import3D.STEP" in help_api.help_lookup("STEP")["api"][0]["member"]
    assert "RouteConnections" in help_api.help_lookup("live_3d_route_wires")["api"][0]["member"]
    for query, expected in (("ConnectionService3D.RouteConnections", "routinggui_h_verlegen"),
                            ("изделия", "articlesgui_h_artikelerstellen"),
                            ("3D макрос", "cabinetgui_h_3dmakroerstellen")):
        assert expected in help_api.help_lookup(query)["topics"][0]["url"]
