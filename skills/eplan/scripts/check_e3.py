"""Read-only check of expected functions and same-sheet logical connections via local EPLAN MCP."""
import argparse
import asyncio
from collections import Counter
import json
import ntpath
import os
from pathlib import Path
import sys

LOCATION = Path(__file__).with_name("server-root.txt")
SERVER = (Path(LOCATION.read_text(encoding="utf-8").strip()) if LOCATION.exists()
          else Path(__file__).resolve().parents[3])


def same_path(a, b):
    return bool(a and b and ntpath.normcase(ntpath.normpath(a)) == ntpath.normcase(ntpath.normpath(b)))


def verify(project, page, layout, functions, wires, plan):
    """Verify a predeclared subset. Never infer requirements from the resulting drawing."""
    errors, evidence, links = [], [], []
    result = dict(project=project, page=page, passed=False, errors=errors, functions=evidence, connections=links,
                  scope="Только соответствие модели заданным требованиям на листе. Заводские схемы и фактический монтаж проверяются отдельно.")
    for data, field in [(layout, "placements"), (functions, "objects"), (wires, "connections")]:
        items = data.get(field)
        if (data.get("success") is not True or not same_path(data.get("project_path"), project)
                or data.get("truncated") is not False or not isinstance(items, list)
                or len(items) != data.get("returned") or len(items) != data.get("matched")):
            errors.append("Неполный ответ или чужая база — " + field)
    if (layout.get("page") != page or wires.get("page") != page or functions.get("kind") != "function"
            or any(o.get("page") != page for o in functions.get("objects", []))):
        errors.append("Не совпадает лист или тип выборки")
    if errors:
        return result

    placements = {i["handle"]: i for i in layout["placements"] if i.get("handle")}
    result["types"] = dict(Counter(i["clrType"] for i in layout["placements"]))
    native = {}
    for f in functions["objects"]:
        h = f.get("handle")
        p = placements.get(h)
        tag = f.get("name")
        if (not p or not tag or not tag.strip("+=# -") or tag != p.get("name")
                or f.get("type") != p["clrType"] or not p.get("symbol", {}).get("name")):
            continue
        values = f.get("values", {})
        native[h] = dict(tag=tag, type=f["type"], symbol=p["symbol"]["name"], handle=h,
                         library=p["symbol"].get("library"), main=values.get("20122"),
                         definition=values.get("20188"), parts=(values.get("partNr") or "").split("¶"),
                         pins=[i["index"] for i in p.get("pins", [])])
    result.update(placed_functions=len(native), logical_connections=len(wires["connections"]))
    if plan is None:
        result.update(inventory_only=True, functions=list(native.values()))
        return result

    if (not isinstance(plan, dict) or set(plan) != {"functions", "connections"}
            or not isinstance(plan["functions"], list) or not plan["functions"]
            or not isinstance(plan["connections"], list)):
        errors.append("Укажите непустой functions и явный список connections")
        return result
    if not plan["connections"]:
        result["scope"] = "Только функции. Электрические связи не проверены."
    confirmed = set()
    for spec in plan["functions"]:
        if (not isinstance(spec, dict) or not spec.get("tag") or not spec.get("type")
                or set(spec) - {"tag", "type", "symbol", "library", "part", "main", "definition", "count"}
                or type(spec.get("count", 1)) is not int or spec.get("count", 1) < 1):
            errors.append("Некорректное требование к функции")
            continue
        matches = [f for f in native.values() if all(
            (k == "count" or (k == "part" and v in f["parts"]) or (k != "part" and f.get(k) == v))
            and (k == "count" or (isinstance(v, str) and v and not v.startswith("ERROR:")))
            for k, v in spec.items())]
        if len(matches) != spec.get("count", 1) or any(f["handle"] in confirmed for f in matches):
            errors.append(dict(expected=spec, found=len(matches), reason="Нет однозначного набора функций"))
            continue
        evidence.extend(matches)
        confirmed.update(f["handle"] for f in matches)

    tags = Counter(p.get("name") for p in placements.values() if p.get("symbol"))
    def endpoint(end, pair):
        h = end.get("handle")
        if h not in confirmed or native[h]["tag"] != end.get("device") or pair[0] != end["device"]:
            return False
        if len(pair) == 3:
            if h != pair[2]:
                return False
        elif tags[pair[0]] != 1:
            return False
        index = end.get("pinIndex")
        if index not in native[h]["pins"]:
            return False
        return index == pair[1] if type(pair[1]) is int else end.get("designation") == pair[1]

    seen = set()
    for spec in plan["connections"]:
        if (not isinstance(spec, dict) or set(spec) - {"a", "b", "mark"}
                or any(not isinstance(spec.get(k), list) or len(spec[k]) not in (2, 3)
                       or not isinstance(spec[k][0], str)
                       or not ((type(spec[k][1]) is int and spec[k][1] >= 0)
                               or (isinstance(spec[k][1], str) and spec[k][1])) for k in ("a", "b"))):
            errors.append("Неверное описание пары выводов")
            continue
        if any(len(spec[k]) == 2 and tags[spec[k][0]] > 1 for k in ("a", "b")):
            errors.append(dict(expected=spec, reason="Повтор ОУ. Уточните handle функции третьим элементом пары."))
            continue
        pairs = []
        for c in wires["connections"]:
            if c.get("page") != page or not c.get("handle") or c.get("clrType") != "Connection":
                continue
            a, b = c.get("from") or {}, c.get("to") or {}
            if any(endpoint(x, spec["a"]) and endpoint(y, spec["b"]) for x, y in [(a,b), (b,a)]):
                pairs.append(c)
        if len(pairs) != 1 or pairs[0]["handle"] in seen:
            errors.append(dict(expected=spec, found=len(pairs), reason="Нет однозначной логической связи"))
        elif "mark" in spec and pairs[0].get("CONNECTION_DESIGNATION") != spec["mark"]:
            errors.append(dict(expected=spec, actual=pairs[0].get("CONNECTION_DESIGNATION"),
                               reason="Маркировка провода не совпадает"))
        else:
            seen.add(pairs[0]["handle"])
            links.append(dict(expected=spec, handle=pairs[0]["handle"],
                              ends=[{k: pairs[0][side].get(k) for k in ("device","handle","designation","pinIndex")}
                                    for side in ("from","to")]))
    result["passed"] = not errors
    return result


async def read_model(project, page, limit, plan):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=str(SERVER/".venv/Scripts/python.exe"),
        args=[str(SERVER/"python/mcp_server/server.py")], cwd=str(SERVER),
        env=dict(os.environ, EPLAN_MCP_MODE="discovery", PYTHONUTF8="1"))
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def call(method, **args):
            raw = await asyncio.wait_for(session.call_tool("eplan_"+method, args), timeout=200)
            d = json.loads(raw.content[0].text)
            if raw.isError or d.get("success") is False:
                raise RuntimeError(d.get("error") or str(d)[:400])
            return d.get("results", d)

        async def tool(name, **args):
            return await call("tools_call", name=name, arguments=args)

        await call("connect", version="2026")
        if not (await call("ping")).get("alive"):
            raise RuntimeError("EPLAN недоступен")
        projects = (await tool("live_open_projects"))["projects"]
        if sum(same_path(x, project) for x in projects) != 1:
            raise RuntimeError("Нужна одна открытая база с точным путём .elk")
        await tool("live_set_target_project", project_path=project)
        status = await call("status")
        if not status.get("pid") or not same_path(status.get("target_project"), project):
            raise RuntimeError("Не подтверждён процесс или целевой проект")
        layout = await tool("live_read_page", page=page, include_pins=True, limit=limit)
        functions = await tool("live_objects_read", kind="function", project=project,
            where=[dict(prop="page", op="eq", value=page)], read=["partNr","20122","20188"],
            limit=limit, timeout_seconds=150)
        wires = await tool("live_read_connections", page=page, limit=limit)
        await call("disconnect")
        result = verify(project, page, layout, functions, wires, plan)
        result["pid"] = status["pid"]
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--page", required=True)
    parser.add_argument("--limit", type=int, default=2500)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--expect", type=Path)
    group.add_argument("--inventory", action="store_true")
    args = parser.parse_args()
    if not Path(args.project).is_absolute() or Path(args.project).suffix.lower() != ".elk" or args.limit < 1:
        parser.error("Нужен абсолютный путь .elk и положительный limit")
    try:
        plan = json.loads(args.expect.read_text(encoding="utf-8-sig")) if args.expect else None
        if args.expect and plan is None:
            raise ValueError("Пустое задание")
        result = asyncio.run(read_model(args.project, args.page, args.limit, plan))
    except Exception as exc:
        while isinstance(exc, BaseExceptionGroup):
            exc = exc.exceptions[0]
        result = {"passed": False, "errors": [str(exc) or type(exc).__name__]}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result.get("passed") or result.get("inventory_only") else 1)
