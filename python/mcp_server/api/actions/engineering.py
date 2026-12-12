"""Typed schematic and Pro Panel operations. No dependency on the focused window."""
import math
import ntpath
import re
from pathlib import Path

from pydantic import StrictBool

from . import target
from ._base import cs_escape
from .fixtures import SCRATCH_ROOT
from .live import _script
from .schematic import _cls
from .scripted import _execute_script

_HELPERS = Path(__file__).with_name("engineering.cs").read_text(encoding="utf-8")


def _text(value):
    if not isinstance(value, str) or "{{" in value or "\0" in value:
        raise ValueError("Expected text without script placeholders or NUL.")
    return '"' + cs_escape(value) + '"'


def _id(value):
    if isinstance(value, (str, int)) and re.fullmatch(r"[1-9][0-9]*", str(value)):
        return _text(str(value))
    raise ValueError("Expected a positive object ID.")


def _xyz(value):
    if (not isinstance(value, list) or len(value) != 3 or
            any(type(v) not in (int, float) or not math.isfinite(v) for v in value)):
        raise ValueError("Expected three finite coordinates [x, y, z] in mm.")
    return "new double[] {" + ",".join(repr(float(v)) for v in value) + "}"


def _path(given):
    pin = target.get()
    path = given if given is not None else pin
    if (not isinstance(path, str) or not ntpath.splitdrive(path)[0] or not ntpath.isabs(path)
            or not path.lower().endswith(".elk") or "{{" in path or "\0" in path):
        raise ValueError("Supply an absolute project_path (.elk) or use live_set_target_project.")
    path = ntpath.normpath(path)
    if pin and ntpath.normcase(ntpath.normpath(pin)) != ntpath.normcase(path):
        raise ValueError("Conflicts with live_set_target_project. Check the pinned path.")
    return path


def _run(name, options, build, extra_helpers=''):
    try:
        path = _path(options["project_path"])
        timeout = options["timeout_seconds"]
        if type(timeout) not in (float, int) or not math.isfinite(timeout) or not 0 < timeout <= 600:
            raise ValueError("timeout_seconds must be in (0, 600].")
        apply = options.get("apply", False)
        allow = options.get("allow_real_project", False)
        if type(apply) is not bool or type(allow) is not bool:
            raise ValueError("apply and allow_real_project must be JSON booleans.")
        if apply and not allow:
            root = ntpath.normcase(ntpath.abspath(SCRATCH_ROOT)).rstrip("\\") + "\\"
            if not ntpath.normcase(ntpath.realpath(path)).startswith(root):
                raise ValueError("Real project requires allow_real_project=true in addition to apply=true.")
        limit, offset = options.get("limit", 50), options.get("offset", 0)
        if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 500 or not 0 <= offset <= 10000000:
            raise ValueError("Expected integer limit 1..500 and offset 0..10000000.")
        finish = "" if "apply" in options else "rows.Finish(results);"
        body = """
            string path = PropText(project, "ProjectLinkFilePath");
            if (!String.Equals(path, %s, StringComparison.OrdinalIgnoreCase))
                throw new Exception("Project path mismatch: " + path);
            bool apply = %s;
            Window rows = new Window(%d, %d);
            %s
            %s
            results["success"] = true;
""" % (_text(path), str(apply).lower(), offset, limit, build(), finish)
        src = _script(_cls("Engineering"), body, extra_helpers=_HELPERS + "\n" + extra_helpers,
                      project_path=path, lock_project=apply)
    except (TypeError, ValueError, OverflowError) as exc:
        return {"success": False, "error": str(exc)}
    raw = _execute_script(src, timeout=timeout, label=name)
    if not raw.get("success"):
        return raw
    result = raw.get("results")
    if (not isinstance(result, dict) or result.get("success") is not True or
            ntpath.normcase(result.get("project_path") or "") != ntpath.normcase(path)):
        return {"success": False, "error": "Unverified project or result.", "results": result}
    return {**{k: v for k, v in raw.items() if k != "results"}, **result}


def live_3d_spaces(project_path: str = None, timeout_seconds: float = 30,
                   limit: int = 50, offset: int = 0) -> dict:
    """List 3D installation spaces, IDs, pages and route counts. Пространства шкафа.
    Use an absolute project_path (.elk) or live_set_target_project for all engineering tools.
    Select space_id from this result. Pagination uses zero-based offset and limit 1..500.
    """
    return _run("live_3d_spaces", locals(), lambda: "Spaces(project, rows, results);")


def live_3d_placements(space_id: str, contains: str = "", object_id: str = None,
                       include_ports: bool = False, limit: int = 50, offset: int = 0,
                       project_path: str = None, timeout_seconds: float = 30) -> dict:
    """Read 3D cabinet placements, parent, article numbers, absolute XYZ and connection points.
    Размещения, изделия и выводы 3D. Filter by name substring or exact object_id.
    include_ports adds local positions, directions and pin names. XYZ is the placement origin in mm.
    """
    def build():
        if type(include_ports) is not bool:
            raise ValueError("include_ports must be boolean.")
        return "Placements(project, %s, %s, %s, %s, rows);" % (
            _id(space_id), _text(contains), _id(object_id) if object_id is not None else '""',
            str(include_ports).lower())
    return _run("live_3d_placements", locals(), build)


def live_3d_views(space_id: str, page_prefix: str = "", limit: int = 50, offset: int = 0,
                  project_path: str = None, timeout_seconds: float = 30) -> dict:
    """Read 3D model views, source IDs, scale and update state. Виды модели на листах ВО.
    page_prefix is the start of the full EPLAN page name, including structure identifiers.
    """
    return _run("live_3d_views", locals(), lambda: "Views(project, %s, %s, rows);" %
                (_id(space_id), _text(page_prefix)))


def live_3d_routes(space_id: str, route_id: str = None, mark: str = "", node_id: str = None,
                   include_points: bool = False, limit: int = 50, offset: int = 0,
                   project_path: str = None, timeout_seconds: float = 30) -> dict:
    """Inspect 3D wire routes by ID, exact mark or duct node. Трассы, короба и точки маршрута.
    Returns endpoints, route nodes, routing status and stored length. include_points adds XYZ.
    """
    def build():
        if type(include_points) is not bool:
            raise ValueError("include_points must be boolean.")
        return "Routes(project, %s, %s, %s, %s, %s, rows);" % (
            _id(space_id), _id(route_id) if route_id is not None else '""', _text(mark),
            _id(node_id) if node_id is not None else '""', str(include_points).lower())
    return _run("live_3d_routes", locals(), build)


def live_wire_audit(page_prefix: str = "", space_id: str = None, mark: str = "",
                    status: str = "", limit: int = 50, offset: int = 0,
                    project_path: str = None, timeout_seconds: float = 45) -> dict:
    """Trace schematic connections to 3D routes. Э3, П3, провода, маркировка, потенциалы и связи 3D.
    page_prefix matches the full page name from its start. mark is exact. space_id checks membership.
    status filters rows by unlinked, other_space, unrouted, mark_mismatch, unmarked or ok.
    Counts cover the whole prefix and mark before status and pagination. Some connections (e.g.
    internal links) legitimately have no route. Does not regenerate connections.
    """
    def build():
        if status not in ("", "unlinked", "other_space", "unrouted", "mark_mismatch", "unmarked", "ok"):
            raise ValueError("Unknown status. See live_wire_audit.")
        return "Audit(project, %s, %s, %s, %s, rows, results);" % (
            _text(page_prefix), _id(space_id) if space_id is not None else '""',
            _text(mark), _text(status))
    return _run("live_wire_audit", locals(), build)


def live_wire_mark(page: str, connection_id: str, expected_mark: str, new_mark: str,
                   apply: StrictBool = False, allow_real_project: StrictBool = False,
                   project_path: str = None, timeout_seconds: float = 30) -> dict:
    """Preview or set one schematic wire designation. Маркировка соединения Э3 с проверкой.
    Use exact page, connection_id and current expected_mark from live_wire_audit.
    Preview by default. Apply requires apply=true and outside scratch also allow_real_project=true.
    Changes the logical connection only. Review 3D mark and definition points afterwards.
    """
    def build():
        if (not isinstance(page, str) or not isinstance(new_mark, str)
                or not page.strip() or not new_mark.strip() or any(c in new_mark for c in "\r\n")):
            raise ValueError("Full page name and a nonempty single-line mark required.")
        return "MarkWire(project, %s, %s, %s, %s, apply, results);" % (
            _text(page), _id(connection_id), _text(expected_mark), _text(new_mark))
    return _run("live_wire_mark", locals(), build)


def live_3d_move(space_id: str, object_id: str, expected_xyz: list, new_xyz: list,
                 apply: StrictBool = False, allow_real_project: StrictBool = False,
                 project_path: str = None, timeout_seconds: float = 30) -> dict:
    """Preview or move one 3D placement to absolute XYZ mm. Перемещение 3D с проверкой координат.
    Use expected_xyz from live_3d_placements. Checks origin within 0.001 mm. Does not reroute,
    check collisions, or update views. Apply requires apply=true and outside scratch also
    allow_real_project=true. Moving a parent can move its children.
    """
    return _run("live_3d_move", locals(), lambda: "MoveItem(project, %s, %s, %s, %s, apply, results);" %
                (_id(space_id), _id(object_id), _xyz(expected_xyz), _xyz(new_xyz)))
