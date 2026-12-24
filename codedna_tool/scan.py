"""scan.py — Read-only first look: most depended-on files with no written rule.

exports: _TEST_DIRS | _TEST_DIR_SUFFIX | _TEST_NAME | _RULES_LINE | is_test_path(rel) | scan_report(root, extensions, exclude, top) | render_scan(report)
used_by: codedna_tool/cli.py → is_test_path, render_scan, scan_report
         codedna_tool/languages/linker.py → is_test_path
         tests/test_scan.py → is_test_path, render_scan, scan_report
related: codedna_tool/audit.py — owns the repository scanner and import graph reused here
rules:   Strictly read-only and must work on a repository that has never seen CodeDNA: this is the
command people try BEFORE deciding to let the tool touch their files.
↳ tests/test_scan.py::test_scan_is_read_only_without_codedna_setup
Report measured facts only (who imports what, whether a rule is written). Never call a file
buggy or risky: a missing rule means "nobody wrote it down", not "something is wrong".
Test files never rank and never count as dependents — they inflate the ranking.
agent:   claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_scan | add zero-write hotspot report for first contact with a repository
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_langs | recognise Foo.Tests, jvmTest and FooTests as test folders; graph now covers same-package references
message: 
"""

from __future__ import annotations

import ast
import re
import shlex
from collections import deque
from pathlib import Path
from typing import Any, Optional

_TEST_DIRS = {"test", "tests", "spec", "specs", "__tests__", "testdata", "fixtures"}
# Foo.Tests (C#), foo-test (Maven), jvmTest / commonTest (Kotlin), FooTests (Swift, Xcode).
_TEST_DIR_SUFFIX = re.compile(r"(?:[._-][Tt]ests?|[a-z0-9]Tests?)$")
_TEST_NAME = re.compile(
    r"^(test_.*|conftest|.*_test|.*_spec|.*\.test|.*\.spec|.*Tests?)\.[A-Za-z.]+$"
)
_RULES_LINE = re.compile(r"^\s*Rules:\s*\S", re.MULTILINE)


def is_test_path(rel: str) -> bool:
    """Tell whether a repo-relative path is test code.

    Rules:   Match whole directory names and naming conventions, never substrings:
             `contest.py` and `latest/` are production code.
    """
    parts = rel.split("/")
    return any(part.lower() in _TEST_DIRS or _TEST_DIR_SUFFIX.search(part) for part in parts[:-1]) or bool(_TEST_NAME.match(parts[-1]))


def _has_written_rule(info) -> bool:
    """Return whether the file carries a module rules: or a function-level Rules: text."""
    from codedna_tool.audit import _declared_fields, _value
    from codedna_tool.cli import _get_extension

    if not info.has_codedna:
        return False
    extension = _get_extension(info.path)
    if _value(_declared_fields(info, extension), "rules").strip().lower() not in {"", "none"}:
        return True
    if extension != ".py":
        return False
    tree = ast.parse(info.path.read_text(encoding="utf-8", errors="replace"))
    return any(
        _RULES_LINE.search(ast.get_docstring(node) or "")
        for node in ast.walk(tree)
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    )


def scan_report(root: Path, extensions: Optional[list[str]] = None,
                exclude: Optional[list[str]] = None, top: int = 10) -> dict[str, Any]:
    """Rank files without a written rule by how many other files import them.

    Rules:   dependents = direct importers; reach = every file reachable through importers.
             Both exclude tests. Order must be deterministic (dependents, reach, path).
    """
    from codedna_tool.audit import _project_root, _scan_repository

    infos, used_by, normalized, selected = _scan_repository(root, extensions, exclude or [])
    dict_set_callers = {
        rel: {caller for caller in used_by.get(rel, {}) if caller != rel and not is_test_path(caller)}
        for rel in infos
    }

    def reach(start: str) -> int:
        seen = {start}
        queue = deque([start])
        while queue:
            for caller in dict_set_callers.get(queue.popleft(), ()):
                if caller not in seen:
                    seen.add(caller)
                    queue.append(caller)
        return len(seen) - 1

    list_str_sources = [rel for rel in selected if not is_test_path(rel)]
    list_str_shared = [rel for rel in list_str_sources if dict_set_callers[rel]]
    list_str_silent = [rel for rel in list_str_shared if not _has_written_rule(infos[rel])]
    list_str_silent.sort(key=lambda rel: (-len(dict_set_callers[rel]), rel))
    # Rules: reach is a graph walk per file — compute it only for files that can be shown,
    # including everything tied with the last place so the tie-break stays exact.
    int_top = max(top, 0)
    if int_top and len(list_str_silent) > int_top:
        int_cutoff = len(dict_set_callers[list_str_silent[int_top - 1]])
        list_str_ranked = [rel for rel in list_str_silent if len(dict_set_callers[rel]) >= int_cutoff]
    else:
        list_str_ranked = list_str_silent if int_top else []
    list_dict_hotspots = [
        {"path": rel, "dependents": len(dict_set_callers[rel]), "reach": reach(rel)}
        for rel in list_str_ranked
    ]
    list_dict_hotspots.sort(key=lambda item: (-item["dependents"], -item["reach"], item["path"]))
    return {
        "command": "scan",
        "root": str(root),
        "project_root": str(_project_root(root)),
        "extensions": normalized,
        "source_files": len(list_str_sources),
        "shared_files": len(list_str_shared),
        "shared_without_rules": len(list_str_silent),
        "hotspots": list_dict_hotspots[:int_top],
        "ok": True,
    }


def _shell_path(path: Path) -> str:
    """Return a copy-pasteable path, relative to the current directory when possible."""
    try:
        path = path.relative_to(Path.cwd())
    except ValueError:
        pass
    return shlex.quote(str(path))


def render_scan(report: dict[str, Any]) -> str:
    """Render the scan as a short, screenshot-sized table.

    Rules:   Always end by stating that nothing was modified; keep to characters that a
             cp1252 Windows console can print.
    """
    out = [f"CodeDNA Scan — {Path(report['root']).name}", ""]
    int_shared = report["shared_files"]
    int_silent = report["shared_without_rules"]
    out.append(f"{report['source_files']} source files, {int_shared} imported by other files (tests excluded)")
    if not int_shared:
        out += ["No imports between these files could be resolved, so there is nothing to rank.",
                "Resolved: Python, Go, Java, Kotlin, C#, PHP, Rust, Swift, Ruby, TypeScript/JavaScript.",
                "VB.NET imports and code found only at run time are not followed.",
                "", "Nothing was modified."]
        return "\n".join(out)
    if not int_silent:
        out += ["Every shared file has at least one written rule.", "", "Nothing was modified."]
        return "\n".join(out)
    out.append(f"{int_silent} of them have no CodeDNA rule telling an agent what must not break")
    if report["hotspots"]:
        first = report["hotspots"][0]
        int_width = max(len("FILE"), *(len(item["path"]) for item in report["hotspots"]))
        out += ["", f"  {'FILE':<{int_width}}  IMPORTED BY  REACHES"]
        for item in report["hotspots"]:
            out.append(f"  {item['path']:<{int_width}}  {item['dependents']:>11}  {item['reach']:>7}")
        out += ["", "IMPORTED BY = files that import it directly. REACHES = files that depend on it, even indirectly.",
                "", f"A change to {first['path']} can reach {first['reach']} other file(s).",
                "Start there, one file only:",
                f"  codedna init {_shell_path(Path(report['project_root']) / first['path'])} --no-llm",
                "then write in its rules: what a caller must never get wrong."]
    out += ["", "Nothing was modified."]
    return "\n".join(out)
