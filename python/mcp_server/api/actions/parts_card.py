"""Variant-specific cards in the selected or an explicitly opened parts database."""
import math
import ntpath
from pathlib import Path
import re
from pydantic import StrictBool

from . import live, scripted
from .engineering import _text
from .schematic import _cls

_FIELDS = {
    "manufacturer": "ARTICLE_MANUFACTURER", "order_nr": "ARTICLE_ORDERNR",
    "type_nr": "ARTICLE_TYPENR", "description": "ARTICLE_DESCR1",
    "description2": "ARTICLE_DESCR2", "description3": "ARTICLE_DESCR3",
    "supplier": "ARTICLE_SUPPLIER", "note": "ARTICLE_NOTE",
    "width_mm": "ARTICLE_WIDTH", "height_mm": "ARTICLE_HEIGHT",
    "depth_mm": "ARTICLE_DEPTH", "weight_kg": "ARTICLE_WEIGHT",
    "macro_3d": "ARTICLE_MACRO", "schematic_macro": "ARTICLE_GROUPSYMBOLMACRO",
    "texture": "ARTICLE_ECABINET_MACRO", "hole_pattern": "ARTICLE_HOLE_PATTERN",
}
_PREVIEW = Path(__file__).with_name("preview.cs").read_text(encoding="utf-8")
_CARD = _PREVIEW + Path(__file__).with_suffix(".cs").read_text(encoding="utf-8")


def _name(value):
    if not isinstance(value, str) or not value.strip() or value != value.strip() or any(c in value for c in "\r\n"):
        raise ValueError("Expected a nonempty exact name without surrounding whitespace.")
    return _text(value)


def _file(value, extensions):
    _name(value)
    if not ntpath.isabs(value) or not ntpath.splitdrive(value)[0] or not value.lower().endswith(extensions):
        raise ValueError("Expected an absolute file path ending with " + ", ".join(extensions))
    return _text(ntpath.normpath(value))


def _token(value, apply):
    if type(apply) is not bool or (apply and not re.fullmatch("[0-9a-f]{64}", value or "")):
        raise ValueError("Run a preview, then pass its preview_token with apply=true.")
    return _text(value or "")


def _card(part_number, variant, database_path, properties=None, apply=False, preview_token=None):
    try:
        db = _file(database_path, (".alk",)) if database_path is not None else '""'
        changes = []
        if properties is not None and (not isinstance(properties, dict) or not properties):
            raise ValueError("properties must be a nonempty object.")
        for k, v in sorted((properties or {}).items()):
            if k not in _FIELDS:
                raise ValueError("Supported fields: " + ", ".join(_FIELDS))
            if k.endswith(("_mm", "_kg")):
                if type(v) not in (int, float) or not math.isfinite(v) or v < 0 or (v == 0 and k != "weight_kg"):
                    raise ValueError(k + " must be a positive finite number (weight may be zero).")
                value = repr(float(v))
            else:
                value = _text(v)
                if k == "macro_3d" and v and not v.lower().endswith(".ema"):
                    raise ValueError("macro_3d expects a graphical .ema macro. Convert STEP first.")
            changes.append("changes.Add(%s, %s);" % (_text(k), value))
        fields = "\n".join('fields.Add("%s", "%s");' % pair for pair in _FIELDS.items())
        body = """
            var fields = new Dictionary<string,string>();
            %s
            var changes = new Dictionary<string,object>();
            %s
            Card(%s, %s, %s, fields, changes, %s, %s, results);
""" % (fields, "\n".join(changes), _name(part_number), _name(variant), db,
       str(apply).lower(), _token(preview_token, apply))
    except (TypeError, OverflowError, ValueError) as exc:
        return {"success": False, "error": str(exc)}
    code = live._script(_cls("PartsCard"), body, extra_helpers=_CARD, require_project=False)
    raw = scripted._execute_script("using Eplan.EplApi.MasterData;\n" + code,
                                   timeout=35, label="parts_db_save" if properties else "parts_db_card")
    if not raw.get("success"):
        return raw
    result = raw.get("results")
    if not isinstance(result, dict) or result.get("success") is not True or (
            result.get("part_number"), result.get("variant")) != (part_number, variant):
        return {"success": False, "error": "Unverified parts database result.", "results": result}
    return result


def parts_db_card(part_number: str, variant: str = "1", database_path: str = None) -> dict:
    """Read an exact part variant, dimensions, graphical macro and pin pattern. База изделий, карточка и выводы 3D.
    Default is the active EPLAN database. Optional absolute database_path opens another existing
    .alk without switching the user setting. A missing variant returns exists=false.
    """
    return _card(part_number, variant, database_path)


def parts_db_save(part_number: str, properties: dict, variant: str = "1", database_path: str = None,
                  apply: StrictBool = False, preview_token: str = None) -> dict:
    """Preview, create or update one part variant transactionally. Добавить или изменить изделие, габариты и 3D-макрос.
    properties accepts manufacturer, order_nr, type_nr, supplier, description, description2, description3,
    note, width_mm, height_mm, depth_mm, weight_kg, macro_3d (.ema, graphical macro 22010),
    schematic_macro, texture and hole_pattern. Numbers use JSON numbers. Unspecified fields stay unchanged.
    Default is the selected DB. database_path can be an existing absolute .alk. First preview,
    then repeat the identical input with apply=true and the returned preview_token after approval.
    Verify with parts_db_card. No project parts or existing placements are refreshed automatically.
    """
    if properties is None:
        return {"success": False, "error": "properties is required"}
    return _card(part_number, variant, database_path, properties, apply, preview_token)
