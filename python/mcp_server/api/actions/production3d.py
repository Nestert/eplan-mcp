"""Selected wire routing and catalogue/STEP workflows in EPLAN Pro Panel."""
from pathlib import Path

from pydantic import StrictBool

from .engineering import _id, _run, _text, _xyz
from .parts_card import _file, _name, _token, _PREVIEW

_PANEL = _PREVIEW + Path(__file__).with_suffix(".cs").read_text(encoding="utf-8")


def _ids(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 500:
        raise ValueError("Supply 1..500 explicit object IDs.")
    ids = [_id(i) for i in items]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate object ID.")
    return "new string[] {" + ",".join(ids) + "}"


def _variant(n, first=False):
    if type(n) is not int or not (0 <= n < 26 or (first and n == -2)):
        raise ValueError("Expected macro variant 0..25 (A..Z).")
    return str(n)


def _operation(name, opts, method, args):
    def build():
        token = _token(opts["preview_token"], opts["apply"])
        return method + "(project,path,apply," + token + ",results," + ",".join(args()) + ");"
    return _run(name, opts, build, _PANEL)


def live_3d_network(space_id: str, limit: int = 50, offset: int = 0,
                    project_path: str = None, timeout_seconds: float = 45) -> dict:
    """Read routing segments, vertices, fill and wire IDs in one space. Сеть трассировки и заполнение."""
    return _run("live_3d_network", locals(), lambda: "Network(project,%s,rows);" % _id(space_id), _PANEL)


def live_3d_route_wires(space_id: str, route_ids: list[str] = None, connection_ids: list[str] = None,
                        mode: str = "network", segment_ids: list[str] = None,
                        apply: StrictBool = False, preview_token: str = None, allow_real_project: StrictBool = False,
                        project_path: str = None, timeout_seconds: float = 90) -> dict:
    """Route selected wires or reroute via Pro Panel. Трассировка выбранных проводов Э3 и 3D.
    Pass route_ids from live_3d_routes with mode network or free. For one network route,
    optional ordered segment_ids from live_3d_network select manual routing with free leads
    (RoutingWithoutNetwork) through the specified segments. Alternatively supply unlinked
    connection_ids from live_wire_audit for first routing in a single-space project.
    Preview first. Repeat with apply=true, preview_token and allow_real_project=true outside scratch.
    Back up before routing. Inspect readback even on error. EPLAN can partially route a batch.
    """
    def args():
        if (connection_ids is None) == (route_ids is None) or mode not in ("network", "free"):
            raise ValueError("Use either route_ids or connection_ids and mode network or free.")
        if connection_ids is not None and (mode != "network" or segment_ids is not None):
            raise ValueError("Initial routing requires automatic network routing.")
        ids = _ids(connection_ids if connection_ids is not None else route_ids)
        if segment_ids is not None and (len(route_ids) != 1 or mode != "network"):
            raise ValueError("An ordered segment path requires one network route.")
        return [_id(space_id), ids, str(connection_ids is not None).lower(), _text(mode),
                _ids(segment_ids) if segment_ids is not None else "null"]
    return _operation("live_3d_route_wires", locals(), "RouteSelected", args)


def live_3d_place_part(space_id: str, part_number: str, xyz: list[float], variant: str = "1",
                       parent_id: str = None, macro_variant: int = -2, apply: StrictBool = False,
                       preview_token: str = None, allow_real_project: StrictBool = False,
                       project_path: str = None, timeout_seconds: float = 60) -> dict:
    """Place a catalogue part at absolute XYZ in mm. Размещение изделия из активной базы в 3D.
    parent_id defaults to the space. Macro variant -2 chooses first available, 0..25 means A..Z.
    Preview then repeat with apply=true, preview_token and allow_real_project=true outside scratch.
    Check clearances, orientation and schematic assignment separately.
    """
    return _operation("live_3d_place_part", locals(), "PlacePart", lambda: [
        _id(space_id), _name(part_number), _name(variant), _xyz(xyz),
        _id(parent_id) if parent_id is not None else '""', _variant(macro_variant, True)])


def live_3d_import_step(step_path: str, apply: StrictBool = False, preview_token: str = None,
                        allow_real_project: StrictBool = False, project_path: str = None,
                        timeout_seconds: float = 120) -> dict:
    """Import an absolute STEP/STP file into a new space. Импорт геометрии STEP.
    Preview checks input and hash. Repeat with apply=true, preview_token and allow_real_project=true
    outside scratch. Select returned root IDs for live_3d_save_macro. Geometry has no automatic pins.
    """
    return _operation("live_3d_import_step", locals(), "ImportStep", lambda: [_file(step_path, (".step", ".stp"))])


def live_3d_save_macro(space_id: str, object_ids: list[str], macro_path: str, variant: int = 0,
                       apply: StrictBool = False, preview_token: str = None, allow_real_project: StrictBool = False,
                       project_path: str = None, timeout_seconds: float = 60) -> dict:
    """Export selected roots with children into a new 3D .ema. Создать графический макрос изделия.
    Use an absolute new file path and variant 0..25 (A..Z). Preview then repeat with apply=true,
    preview_token and allow_real_project=true outside scratch. Assign via parts_db_save macro_3d.
    """
    return _operation("live_3d_save_macro", locals(), "SaveMacro", lambda: [
        _id(space_id), _ids(object_ids), _file(macro_path, (".ema",)), _variant(variant)])


def live_3d_add_segment(space_id: str, start_xyz: list[float], end_xyz: list[float],
                        apply: StrictBool = False, preview_token: str = None, allow_real_project: StrictBool = False,
                        project_path: str = None, timeout_seconds: float = 45) -> dict:
    """Add one straight routing segment in space coordinates (mm). Добавить участок сети трассировки.
    Preview and repeat with apply=true, preview_token and allow_real_project=true outside scratch.
    Verify network connectivity and clearances separately.
    """
    def args():
        values = [_id(space_id), _xyz(start_xyz), _xyz(end_xyz)]
        if all(abs(a-b) <= 0.001 for a,b in zip(start_xyz,end_xyz)):
            raise ValueError("Segment endpoints coincide.")
        return values
    return _operation("live_3d_add_segment", locals(), "AddSegment", args)


def live_3d_connect_ports(space_id: str, start_id: str, start_index: int, end_id: str, end_index: int,
                          apply: StrictBool = False, preview_token: str = None, allow_real_project: StrictBool = False,
                          project_path: str = None, timeout_seconds: float = 45) -> dict:
    """Create a standalone 3D connection between placement ports. Соединить выводы изделий в 3D.
    Use object IDs and port indices from live_3d_placements(include_ports=true). No schematic edits.
    Prefer live_3d_route_wires(connection_ids=...) for existing schematic wires.
    Preview and repeat with apply=true, preview_token and allow_real_project=true outside scratch.
    Then route the new route_id using live_3d_route_wires.
    """
    def args():
        if any(type(i) is not int or not 0 <= i <= 32767 for i in (start_index,end_index)):
            raise ValueError("Invalid port index.")
        if str(start_id)==str(end_id) and start_index==end_index:
            raise ValueError("Choose distinct ports.")
        return [_id(space_id), _id(start_id), str(start_index), _id(end_id), str(end_index)]
    return _operation("live_3d_connect_ports", locals(), "ConnectPorts", args)
