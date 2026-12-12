"""Pro Panel and parts catalogue contracts. No live writes."""
import pytest
import api.actions as api
from api.actions import target, scripted, engineering
from tool_annotations import TOOL_FLAGS

@pytest.fixture(autouse=True)
def pin(monkeypatch):
    monkeypatch.setattr(target, "_target", "D:/test.elk")
    monkeypatch.setattr(engineering, "_execute_script", lambda *a, **kw: pytest.fail("sent to EPLAN"))
    monkeypatch.setattr(scripted, "_execute_script", lambda *a, **kw: pytest.fail("sent to EPLAN"))


@pytest.mark.parametrize("name,flag", [
    ("parts_db_card", "read"), ("parts_db_save", "eplan"),
    ("live_3d_network", "read"), ("live_3d_route_wires", "project"),
    ("live_3d_place_part", "project"), ("live_3d_import_step", "project"),
    ("live_3d_save_macro", "idempotent")])
def test_discovery(name,flag):
    assert name in api.__all__
    assert TOOL_FLAGS["eplan_"+name] == flag


@pytest.mark.parametrize("args", [
    {}, {"route_ids":[]}, {"route_ids":["1","1"]}, {"route_ids":["x"]},
    {"route_ids":[1],"connection_ids":[1]}, {"route_ids":[1],"mode":"oops"},
    {"route_ids":[2],"apply":True,"allow_real_project":True},
    {"connection_ids":[1],"mode":"free"}, {"route_ids":[1,2],"segment_ids":[3]},
    {"route_ids":[1],"segment_ids":[2],"mode":"free"}])
def test_reject_ambiguous_route(args):
    assert not api.live_3d_route_wires("1",**args)["success"]


@pytest.mark.parametrize("props", [
    {}, {"width_mm":0}, {"depth_mm":float("nan")}, {"macro_3d":"C:/a.stp"},
    {"bad":1}, {"manufacturer":"{{RESULT_PATH}}"}, {"weight_kg":True}])
def test_bad_card(props):
    assert not api.parts_db_save("A",props)["success"]


def test_db_never_blind_write():
    assert not api.parts_db_save("A",{"width_mm":2},apply=True)["success"]
    assert not api.parts_db_save("A",{"width_mm":2},apply="yes")["success"]
    assert not api.parts_db_card("A",database_path="other.alk")["success"]
    assert not api.parts_db_card("A",variant="")["success"]


def test_file_and_geometry_guards(tmp_path):
    assert not api.live_3d_import_step("a.step")["success"]
    assert not api.live_3d_import_step("C:/t.ema")["success"]
    assert not api.live_3d_place_part("1","A",[1,2,float("inf")])["success"]
    assert not api.live_3d_place_part("1","A",[1,2,3],variant="")["success"]
    assert not api.live_3d_save_macro("1",[],"D:/t.ema")["success"]
    out = tmp_path/"test.ema"
    out.write_text("keep")
    assert not api.live_3d_save_macro("1",["2"],str(out),apply=True,allow_real_project=True)["success"]
    assert out.read_text()=="keep"


def test_legacy_create_rejects_partial_result(monkeypatch):
    monkeypatch.setattr(scripted, "_execute_script", lambda source: source)
    src=scripted.parts_db_create("test", {"ARTICLE_DESCR1":"Test"})
    assert "CreateTransaction" in src and "Rollback" in src and "Commit" in src
    assert "FirstOrDefault" not in scripted.parts_db_update("test","Manufacturer","demo")


@pytest.mark.parametrize("a,b", [([1,2,3],[1,2,3]),([0,0],[0,1,2]),([1,2,3],[0,1,float("nan")])])
def test_segment_guard(a,b):
    assert not api.live_3d_add_segment("1",a,b)["success"]


@pytest.mark.parametrize("i,j", [(0,0),(-1,1),(1,32768),(True,2)])
def test_pin_guard(i,j):
    assert not api.live_3d_connect_ports("1","2",i,"2",j)["success"]


def test_network_tools():
    for n in ("live_3d_add_segment","live_3d_connect_ports"):
        assert n in api.__all__ and TOOL_FLAGS["eplan_"+n]=="project"


def test_route_selection_and_stale_token(monkeypatch):
    generated = []
    def capture(script, **kw):
        generated.append(script)
        return {"success": True, "results": {"success": True, "project_path": "D:\\test.elk"}}
    monkeypatch.setattr(engineering, "_execute_script", capture)
    params = dict(route_ids=["21"], segment_ids=["99", "7"])
    assert api.live_3d_route_wires("123", **params)["success"]
    assert 'bool apply = false;' in generated[-1]
    assert 'new string[] {"99","7"}' in generated[-1]
    assert not api.live_3d_route_wires("123", **params, apply=True, preview_token="a"*64)["success"]
    assert len(generated)==1
    assert api.live_3d_route_wires("123", **params, apply=True, preview_token="a"*64,
                                   allow_real_project=True)["success"]
    assert 'bool apply = true;' in generated[-1]


def test_card_refuses_wrong_response(monkeypatch):
    def capture(script, **kw):
        assert 'Card("MCP.TEST", "E"' in script
        return {"success": True, "results": {"success": True, "part_number": "MCP.TEST", "variant": "1"}}
    monkeypatch.setattr(scripted,"_execute_script",capture)
    assert not api.parts_db_card("MCP.TEST",variant="E")["success"]
