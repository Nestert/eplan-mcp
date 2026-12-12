"""Functional model validation on synthetic placements, no customer fixtures."""
from pathlib import Path
import importlib.util

path = Path(__file__).resolve().parents[2] / "skills/eplan/scripts/check_e3.py"
spec = importlib.util.spec_from_file_location("check_e3", path)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def sample():
    a, b = "+LAB-Q1", "+LAB-X1:1"
    plan = dict(functions=[dict(tag=a, type="Function"), dict(tag=b, type="Terminal")],
                connections=[dict(a=[a,"2"], b=[b,"1"], mark="W1")])
    info = dict(project_path="D:/demo.elk", page="+LAB/1", success=True, truncated=False)
    def end(h, name, pin):
        return dict(handle=h, device=name, pinIndex=0, designation=pin)
    functions = [dict(handle=str(i), name=f["tag"], type=f["type"], page=info["page"])
                 for i,f in enumerate(plan["functions"])]
    page = dict(info, matched=2, returned=2, placements=[
        dict(handle=f["handle"], name=f["name"], clrType=f["type"],
             symbol={"name":"demo"}, pins=[{"index":0}]) for f in functions])
    objects = dict(info, matched=2, returned=2, objects=functions, kind="function")
    wire = {"page":info["page"], "handle":"c", "clrType":"Connection", "CONNECTION_DESIGNATION":"W1",
            "from":end("0",a,"2"), "to":end("1",b,"1")}
    return info["project_path"], info["page"], page, objects, dict(info, matched=1, returned=1, connections=[wire]), plan


def test_native_proof_and_wrong_pin():
    args = sample()
    assert check.verify(*args)["passed"]
    args[4]["connections"][0]["to"]["designation"] = "2"
    assert not check.verify(*args)["passed"]


def test_graphical_imitation():
    args = sample()
    args[2]["placements"][0]["clrType"] = "Text"
    assert not check.verify(*args)["passed"]


def test_unverified_read():
    for patch in [dict(truncated=True), dict(project_path="C:/copy.elk"), dict(matched=42)]:
        args = sample()
        args[3].update(patch)
        assert not check.verify(*args)["passed"]


def test_second_wire_with_other_mark():
    args = sample()
    wires = args[4]
    wires["connections"].append(dict(wires["connections"][0], handle="d", CONNECTION_DESIGNATION="W2"))
    wires.update(matched=2, returned=2)
    assert not check.verify(*args)["passed"]


def test_two_contacts_require_explicit_handle():
    args = sample()
    for data, field in [(args[2], "placements"), (args[3], "objects")]:
        data[field].append(dict(data[field][0], handle="aux"))
        data.update(matched=3, returned=3)
    args[5]["functions"][0]["count"] = 2
    assert not check.verify(*args)["passed"]
    args[5]["connections"][0]["a"].append("aux")
    assert not check.verify(*args)["passed"]
    args[5]["connections"][0]["a"][2] = "0"
    assert check.verify(*args)["passed"]
