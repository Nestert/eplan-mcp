"""Internal native EPLAN snapshots and restore probes. No focus-based actions."""
import os
import tempfile
from pathlib import Path

import archive_versions
import protection

from . import engineering, fixtures, live, target
from .engineering import _text
from .schematic import _cls
from .scripted import _execute_script


_HELPERS = r"""
    static int CountObjects(IEnumerable objects)
    {
        int n = 0;
        foreach (object obj in objects) n++;
        return n;
    }

    static object SnapshotCounts(object p)
    {
        int spaces = 0, routes = 0;
        foreach (object space in Seq(p, "InstallationSpaces"))
        {
            spaces++;
            routes += CountObjects(Seq(space, "Connection3Ds"));
        }
        return new {
            pages = CountObjects(Seq(p, "Pages")),
            functions = CountObjects(FindAll(p, "GetFunctions", "FunctionsFilter")),
            connections = CountObjects(FindAll(p, "GetConnections", "ConnectionsFilter")),
            spaces = spaces, routes = routes
        };
    }

    static void ConfirmProject(object p, string path)
    {
        if (p == null || !String.Equals(path, PropText(p, "ProjectLinkFilePath"),
                                         StringComparison.OrdinalIgnoreCase))
            throw new Exception("Unexpected project, expected " + path);
    }

    static void CheckDestination(string folder)
    {
        if ((File.GetAttributes(folder) & FileAttributes.ReparsePoint) != 0 ||
            Directory.GetFileSystemEntries(folder).Length != 0)
            throw new Exception("Unsafe or occupied destination: " + folder);
    }
"""

# The native methods silently replace existing files. Both receive fresh,
# empty directories, never a user's destination or a working project folder.
_BACKUP = r"""
            results["baseline"] = SnapshotCounts(project);
            Type service = FindType("Eplan.EplApi.HEServices.Backup");
            MethodInfo save = RequireMethod(service, "Project", new string[] {
                "String", "String", "String", "String", "Type", "Double", "Amount",
                "Boolean", "Boolean", "Boolean", "Boolean" }, false);
            using (IDisposable backup = (IDisposable)Activator.CreateInstance(service))
            {
                CheckDestination(folder);
                // All, unsplit, no DISAM compression, DOC and Images included,
                // no copying of external references into the source project.
                Call(save, backup, new object[] { source, "", folder, "project.zw1",
                    Enum.Parse(save.GetParameters()[4].ParameterType, "MakeBackup"), 0.0,
                    Enum.Parse(save.GetParameters()[6].ParameterType, "All"),
                    false, true, true, false });
            }
"""

_RESTORE = r"""
            string clone = %s;
            string database = Path.ChangeExtension(clone, ".edb");
            Type service = FindType("Eplan.EplApi.HEServices.Restore");
            MethodInfo restore = RequireMethod(service, "Project", new string[] {
                "StringCollection", "String", "String", "Boolean", "Boolean" }, false);
            var archives = new System.Collections.Specialized.StringCollection();
            archives.Add(%s);
            using (IDisposable restorer = (IDisposable)Activator.CreateInstance(service))
            {
                CheckDestination(folder);
                Call(restore, restorer, new object[] {
                    archives, folder, Path.GetFileNameWithoutExtension(clone), false, true });
            }
            if (!File.Exists(clone) || !Directory.Exists(database) ||
                ((File.GetAttributes(clone) | File.GetAttributes(database))
                  & FileAttributes.ReparsePoint) != 0 ||
                File.Exists(Path.Combine(database, "NeedsDiagnostics.marker")))
                throw new Exception("Unexpected or damaged restore: " + clone);

            Type pmType = FindType("Eplan.EplApi.DataModel.ProjectManager");
            using (IDisposable pm = (IDisposable)Activator.CreateInstance(pmType))
            {
                MethodInfo open = RequireMethod(pmType, "OpenProject",
                    new string[] { "String", "OpenMode", "Boolean" }, false);
                object mode = Enum.Parse(open.GetParameters()[1].ParameterType, "ReadOnly", true);
                for (int pass = 0; pass < 2; ++pass)
                {
                    object copy = Call(open, pm, new object[] { clone, mode, false });
                    ConfirmProject(copy, clone);
                    try
                    {
                        results["restored_path"] = PropText(copy, "ProjectLinkFilePath");
                        object counts = SnapshotCounts(copy);
                        if (pass == 1 && !Object.Equals(results["baseline"], counts))
                            throw new Exception("Restored counts changed on reopen.");
                        results["baseline"] = counts;
                    }
                    finally
                    {
                        Call(RequireMethod(copy.GetType(), "Close", new string[0], false),
                             copy, new object[0]);
                    }
                    foreach (object p in Seq(pm, "OpenProjects"))
                        if (String.Equals(PropText(p, "ProjectLinkFilePath"), clone,
                                          StringComparison.OrdinalIgnoreCase))
                            throw new Exception("Restored project still open: " + clone);
                }
                results["closed"] = true;
            }
"""


class _SourceIntegrity(ValueError):
    pass


def _check_project(path):
    if protection._marker(path):
        raise _SourceIntegrity(f"NeedsDiagnostics.marker for {path}")


def _paths(project_path, archive_path):
    source, archive = Path(project_path), Path(archive_path)
    for path, suffix in ((source, ".elk"), (archive, ".zw1")):
        if (not path.is_absolute() or path.suffix.lower() != suffix or ".." in path.parts
                or "{{" in str(path) or ":" in str(path)[len(path.anchor):]):
            raise ValueError(f"Expected an absolute {suffix} path.")
    if source != Path(target.get()) or not source.is_file():
        raise ValueError("Expected the pinned project .elk.")
    _check_project(source)
    if any(p.suffix.lower() == ".edb" for p in archive.resolve().parents):
        raise ValueError("Refusing to archive inside a project database.")
    return source, archive


def _valid_counts(data):
    return (isinstance(data, dict) and
            data.keys() == {"pages", "functions", "connections", "spaces", "routes"} and
            all(type(n) is int and n >= 0 for n in data.values()))


def _run(source, folder, action, body):
    code = """
            string source = %s;
            string folder = %s;
            ConfirmProject(project, source);
            %s
            ConfirmProject(ResolveProject(source), source);
            results["success"] = true;
""" % (_text(str(source)), _text(str(folder)), body)
    # The native backup takes its own lock. Never request Project.LockObject.
    script = live._script(_cls("SafeArchive"), code, project_path=str(source),
                          extra_helpers=engineering._HELPERS + _HELPERS, lock_project=False)
    raw = _execute_script(script, timeout=600, label=action)
    issue = protection._problem(raw)
    if issue == "ProjectIntegrity":
        return {**raw, "success": False, "errorType": issue,
                "error": raw.get("error") or "EPLAN reported a project integrity issue."}
    if issue == "UnknownOutcome":
        return {**raw, "success": False, "outcome": "unknown", "retry_safe": False,
                "error": raw.get("error") or raw.get("message") or "Unconfirmed EPLAN action."}
    if raw.get("success") is not True:
        detail = raw.get("error") or raw.get("message") or raw.get("errorType")
        return {**raw, "success": False, "error": detail or f"{action} failed"}
    data = raw.get("results")
    if (not isinstance(data, dict) or data.get("success") is not True or
            Path(data.get("project_path") or "") != source or not _valid_counts(data.get("baseline"))):
        return {"success": False, "error": "Unverified source project or counts.", "results": data}
    _check_project(source)
    return {**{k: v for k, v in raw.items() if k != "results"}, **data}


def _require_archive(path):
    if not path.is_file() or path.resolve() != path or path.stat().st_size == 0:
        raise ValueError(f"Expected a nonempty native archive: {path}")


def create_archive(project_path: str, archive_path: str) -> dict:
    """Back up one pinned, open project to a new .zw1. Preserve uncertain results."""
    result = {"archive_path": archive_path}
    try:
        source, archive = _paths(project_path, archive_path)
        if os.path.lexists(archive):
            raise FileExistsError(f"Archive already exists: {archive}")
        folder = Path(tempfile.mkdtemp(prefix="backup_", dir=archive.parent.resolve(strict=True)))
        stage = folder / "project.zw1"
        result["staging_path"] = str(stage)
        result.update(_run(source, folder, "create_archive", _BACKUP))
        if not result.get("success"):
            return result
        _require_archive(stage)
        # Never replace a competing writer. os.rename has that guarantee only on Windows.
        if os.name == "nt":
            stage.rename(archive)
        else:
            os.link(stage, archive)
            stage.unlink()
        result.pop("staging_path")
        folder.rmdir()
        return result
    except _SourceIntegrity as exc:
        return {**result, "success": False, "errorType": "ProjectIntegrity", "error": str(exc)}
    except (OSError, TypeError, ValueError) as exc:
        return {**result, "success": False, "error": str(exc)}


def verify_archive(project_path: str, archive_path: str, baseline: dict) -> dict:
    """Restore under SCRATCH_ROOT. Keep failed or uncertain restores for inspection."""
    result = {"archive_path": archive_path}
    try:
        source, archive = _paths(project_path, archive_path)
        _require_archive(archive)
        if not _valid_counts(baseline):
            raise ValueError("Missing or invalid backup counts.")
        root = Path(fixtures.SCRATCH_ROOT).resolve()
        if any(p.suffix.lower() == ".edb" for p in (root, *root.parents)):
            raise ValueError("Scratch root is inside a project database.")
        root.mkdir(parents=True, exist_ok=True)
        archive_versions._space(root, archive.stat().st_size)
        folder = Path(tempfile.mkdtemp(prefix="verify_", dir=root))
        clone = folder / (folder.name + ".elk")
        if not fixtures._inside_scratch(str(clone)) or folder.resolve().parent != root:
            raise ValueError("Invalid scratch destination.")
        result["scratch_path"] = str(clone)
        body = _RESTORE % (_text(str(clone)), _text(str(archive)))
        result.update(_run(source, folder, "verify_archive", body))
        if not result.get("success"):
            return result
        if (Path(result.get("restored_path") or "") != clone or result.get("closed") is not True
                or not clone.is_file() or not clone.with_suffix(".edb").is_dir()
                or any(p.resolve() != p for p in (clone, clone.with_suffix(".edb")))):
            raise ValueError("Restored project identity or closure unconfirmed.")
        if protection._marker(clone):
            raise ValueError(f"Restored project needs diagnostics: {clone}")
        if result["baseline"] != baseline:
            raise ValueError("Restored project counts differ from the backup baseline.")
        discarded = fixtures.scratch_project_discard(str(clone), close_first=False)
        if not discarded.get("success"):
            raise OSError(discarded.get("error") or "Scratch cleanup failed.")
        folder.rmdir()
        result["discarded"] = True
        return result
    except _SourceIntegrity as exc:
        return {**result, "success": False, "errorType": "ProjectIntegrity", "error": str(exc)}
    except (OSError, TypeError, ValueError) as exc:
        return {**result, "success": False, "error": str(exc)}
