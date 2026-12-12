"""Read-only help from installed EPLAN XML and a curated official topic index."""
import re
from pathlib import Path
import xml.etree.ElementTree as ET

from connection.versions import detect_installed_versions
from eplan_connection import get_manager

# Only link pages checked in this edition. Never substitute another year.
_PORTAL = "https://www.eplan.help/en-us/Infoportal/Content/Plattform/2026/Content/htm/"
_API = "https://www.eplan.help/en-US/infoportal/content/api/2026/index.html"
# Alias stems, XML member search, caption and official platform topic.
_TOPICS = (
    ("оу э3 e3 схем устройств уго device schematic", "DeviceService", "Вставка устройств",
     "devicelistgui_h_geraeteeinfuegen"),
    ("оу э3 e3 функц function уго", "Function.Create", "Вставка функций",
     "xfctdefbrowsergui_h_funktioneneinfuegen"),
    ("шаблон template", "FunctionTemplate", "Шаблоны функций",
     "articlesgui_r_funktionsschablone"),
    ("э3 e3 соедин провод connection connect", "ConnectionService", "Соединения",
     "connectionbrowsergui_k_arbeitsweiseverbindungen"),
    ("маркиров нумерац wire mark renumber", "Renumber", "Обозначения соединений",
     "wirenumberinggui_h_verbnumbezeichnen"),
    ("клемм terminal", "TerminalStrip", "Управление клеммниками", "terminalgui_k_verwaltungleisten"),
    ("потенциал сигнал potential signal", "Potential", "Потенциалы и сигналы", "potentialbrowsergui_k_start"),
    ("издел артикул баз parts part article вариант", "MDPartsDatabase.AddPart", "Создание изделий",
     "articlesgui_h_artikelerstellen"),
    ("3d 3д размещ монтаж шкаф панел placement place", "Placement3DService", "Монтаж в Pro Panel",
     "cabinetgui_k_start"),
    ("step stp импорт import3d", "Import3D.STEP", "Импорт 3D-данных",
     "cabinetgui_h_3dgrafikimportieren"),
    ("макрос macro step", "WindowMacro.Create", "Создание 3D-макроса", "cabinetgui_h_3dmakroerstellen"),
    ("трасс маршрут проклад route routing wires", "ConnectionService3D.RouteConnection",
     "Трассировка соединений", "routinggui_h_verlegen"),
    ("трасс маршрут сегмент сеть network segment routing route", "ConnectionService3D.CreateRoutingSegments",
     "Создание сети маршрутов", "routinggui_h_streckennetzerzeugen"),
    ("вид модельн view", "ModelView", "Вставка модельных видов", "gededit3dgui_h_bearbeiten"),
    ("отчет ведомост спецификац перечен сп report", "Reports.CreateReport", "Отчёт из шаблона",
     "formgeneratorgui_h_auswertungausvorlage"),
    ("резерв архив backup zw1 копи", "Backup.Project", "Резервное копирование", "availableactions_o_backup"),
    ("восстанов restore zw1", "Restore.Project", "Восстановление", "availableactions_o_restore"),
    ("действи action", "ActionManager", "Действия EPLAN", "availableactions_o_eplanaktionen"),
)


def _flatten(node):
    parts = [node.text or ""]
    for child in node:
        parts.extend([child.get("cref") or child.get("name") or "", _flatten(child), child.tail or ""])
    return " ".join(" ".join(parts).split())


def _entry(file, name, member):
    fields = []
    for child in member:
        key = child.get("name") or child.get("cref") or ""
        fields.append(f"{child.tag} {key}".strip() + ": " + _flatten(child))
    body = "\n".join(fields)
    return dict(file=str(file), member=name, documentation=body[:3000], truncated=len(body) > 3000)


def _matches(path, words, aliases, full_query):
    """Rank declarations before parameter references and broader topic matches."""
    hits = []
    with path.open("rb") as xml:
        for _, member in ET.iterparse(xml):
            if member.tag != "member":
                continue
            name = member.get("name", "")
            normalized = name.casefold()
            declaration = normalized.partition("(")[0]
            rank = None
            if full_query == normalized or declaration.endswith("." + full_query):
                rank = 0
            elif "." in full_query:
                if declaration.removeprefix("t:") == full_query or normalized.startswith(full_query + "("):
                    rank = 0
            elif all(w in declaration for w in words):
                rank = 1
            elif all(w in normalized for w in words):
                rank = 2
            else:
                rank = next((i + 3 for i, alias in enumerate(aliases)
                             if "." + alias in declaration), None)
            if rank is not None:
                hits.append((rank, len(name), name, _entry(path, name, member)))
            member.clear()
    return hits


def help_lookup(query: str, version: str = None, limit: int = 5, offset: int = 0) -> dict:
    """Search installed EPLAN API XML and official help links. Справка EPLAN, Э3, 3D, изделия.

    Use a topic in Russian or English, an MCP name, or an API member such as
    ConnectionService3D.RouteConnections. Open the returned platform topic to check
    prerequisites. Links are not fetched. No project or network access. Version is
    the connected major release or the sole installed release, e.g. "2026".
    limit (1..15) and offset page through the matching local overloads.
    """
    query = query.strip()
    normalized = query.casefold().replace("ё", "е")
    words = re.findall(r"[^\W_]+", normalized)
    if not words or len(query) < 2 or len(query) > 180 or not 1 <= limit <= 15 or offset < 0:
        return dict(success=False, error="Provide a topic or API name (2..180), limit 1..15 and offset >= 0.")
    manager = get_manager()
    server = str(manager.server_version or "") if manager.connected else ""
    major = "2.9" if server.startswith("2.9") else server.partition(".")[0]
    installs = detect_installed_versions()
    selected = version or major or manager.target_version
    if not selected and len(installs) == 1:
        selected = installs[0]["version"]
    if not selected or not re.fullmatch(r"(?:20\d\d|2\.9)", selected):
        return dict(success=False, error="Specify a release or check eplan_status and eplan_versions.")
    if major and selected != major:
        return dict(success=False, error="Requested release differs from connected EPLAN.", server_version=server)

    topics, aliases, warnings = [], [], []
    if selected == "2026":
        candidates = []
        for stems, member, title, page in _TOPICS:
            position = next((i for i, word in enumerate(words)
                             if any(word == stem or (len(stem) > 2 and word.startswith(stem))
                                    for stem in stems.split())), None)
            if member.casefold() in normalized:
                position = -len(member)
            elif position is not None and words[position] in ("3d", "3д"):
                position = len(words)  # General layout help follows task-specific topics.
            if position is not None:
                candidates.append((position, member.casefold(), title, page))
        for _, member, title, page in sorted(candidates, key=lambda item: item[0]):
            topics.append(dict(title=title, url=_PORTAL + page + ".htm"))
            aliases.append(member)
        if "." in query:
            aliases.clear()  # Qualified API names should list only their own overloads.
    else:
        warnings.append("No curated platform links for this release. Use its F1 help.")
    installation = next((v for v in installs if v["version"] == selected), None)
    local_version = installation["full_version"] if installation else None
    if installation and server and not (server == local_version or server.startswith(local_version + ".")
                                        or local_version.startswith(server + ".")):
        warnings.append("Local API build differs from the connected server. XML excluded.")
        installation = None
    if not server:
        warnings.append("Server build unconfirmed. Check eplan_status before applying changes.")
    files = sorted(Path(installation["bin"]).glob("Eplan.EplApi.*u.xml")) if installation else []
    if not files:
        warnings.append("No matching local API XML. Check the installed help.")
    matches = []
    for file in files:
        try:
            matches.extend(_matches(file, words, aliases, normalized))
        except (OSError, ET.ParseError) as exc:
            warnings.append(f"{file.name}: {exc}")
    if "." not in query and any(hit[0] == 0 for hit in matches):
        matches = [hit for hit in matches if hit[0] == 0]
    # STEP also names Progress.Step. Put the CAD import method first.
    matches.sort(key=lambda item: (item[0], normalized == "step" and ".Import3D.STEP(" not in item[2],
                                    item[1], item[2]))
    end = offset + limit
    result = dict(success=bool(matches or topics), version=selected, server_version=server or None,
                  api_version=local_version if files else None, api_total=len(matches),
                  api=[hit[3] for hit in matches[offset:end]], next_offset=end if end < len(matches) else None,
                  topics=topics, api_help=_API if selected == "2026" else None, warnings=warnings)
    if not result["success"]:
        result["error"] = "No matching reference. Try the exact API member or the installed F1 help."
    return result
