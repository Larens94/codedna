"""context.py — Pre-edit context pack: rules of imported files and rule→test links.

exports: RULE_TEST_MARK | _LINK_LINE | _RULES_START | _MODULE_RULE_LINES | _HOOK_CHAR_LIMIT | _HOOK_MODULE_RULE_LINES | _HOOK_SYMBOL_RULE_LINES | _RELATED_LINES | _MESSAGE_LINES | rule_test_links(text) | python_docstring_links(source) | check_rule_test_link(project_root, link) | context_report(root, target) | render_context(report, limit, module_cap, symbol_cap) | hook_payload(root, event)
used_by: codedna_tool/audit.py → check_rule_test_link, python_docstring_links, rule_test_links
         codedna_tool/cli.py → context_report, hook_payload, render_context
         codedna_tool/hooks.py → _header_rules, hook_payload
         tests/test_context.py → check_rule_test_link, context_report, hook_payload, render_context, rule_test_links
related: codedna_tool/audit.py — impact_report walks used_by (who calls me); this walks deps (whom I call)
rules:   Strictly read-only. For Python, TS/JS and Ruby requires only the target and its direct imports are
parsed. Java, Kotlin, C#, VB.NET, PHP and Swift also need the files that declare the names in use: the
linker searches all sources of the language for them (1 to 8 s on 8 million lines; hooks allow 15 s).
A rule→test link is a line starting with ↳ inside rules:/Rules: text, written as a
repo-relative path with optional ::name parts (pytest node-id shape for Python tests).
check_rule_test_link proves the test EXISTS, never that it passes or covers the rule.
hook_payload must never raise and never block an edit: any failure returns None.
↳ tests/test_context.py::test_context_cli_hook_never_fails
A test name cannot contain spaces: the link ends at the first whitespace.
agent:   claude-fable-5-2 | anthropic | 2026-12-22 | s_20261222_context | add context pack for imported-file rules and verifiable rule→test links
message: "non-Python deps resolve from the nearest package root found by walking up from the file; unverified on deep polyglot monorepos"
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_langs | reset the linker index; dependencies now include same-package references
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_features | context also returns related, wiki, open messages and whether the file has a header
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_limits | single-file lookup; headers of imports are read without resolving their own imports
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any, Optional

RULE_TEST_MARK = "↳"
_LINK_LINE = re.compile(r"^[\s/#*'\-]*" + RULE_TEST_MARK + r"\s*(\S+)")
_RULES_START = re.compile(r"^\s*Rules:\s?(.*)$")
_MODULE_RULE_LINES = 12
_HOOK_CHAR_LIMIT = 2500
_HOOK_MODULE_RULE_LINES = 4
_HOOK_SYMBOL_RULE_LINES = 4
_RELATED_LINES = 5
_MESSAGE_LINES = 3


def rule_test_links(text: str) -> list[str]:
    """Return the test references declared with ↳ lines in a rules text, in order.

    Rules:   Only a line that STARTS with the mark (after comment punctuation) is a link;
             a mark in the middle of prose is ignored.
    """
    links = []
    for line in (text or "").splitlines():
        match = _LINK_LINE.match(line)
        if match and match.group(1) not in links:
            links.append(match.group(1))
    return links


def python_docstring_links(source: str) -> list[str]:
    """Return ↳ links from every module, class and function docstring of a Python source.

    Rules:   Read docstrings through the AST so string literals in code never count as links.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    links: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            for link in rule_test_links(ast.get_docstring(node) or ""):
                if link not in links:
                    links.append(link)
    return links


def check_rule_test_link(project_root: Path, link: str) -> Optional[str]:
    """Return why a rule→test link is broken, or None when the test exists.

    Rules:   Path is repo-relative. For Python tests every ::part must be a def/class nested
             in order (pytest node id; a [param] suffix is ignored). For other languages the
             last name must appear as a whole word in the test file.
    """
    str_path, *names = link.split("::")
    test_path = project_root / str_path
    if not test_path.is_file():
        return f"file not found: {str_path}"
    names = [re.sub(r"\[.*$", "", name) for name in names if name]
    if not names:
        return None
    source = test_path.read_text(encoding="utf-8", errors="replace")
    if test_path.suffix != ".py":
        if re.search(r"\b" + re.escape(names[-1]) + r"\b", source):
            return None
        return f"no '{names[-1]}' in {str_path}"
    try:
        nodes: list[ast.AST] = list(ast.parse(source).body)
    except SyntaxError:
        return f"cannot parse {str_path}"
    for name in names:
        found = next((node for node in nodes
                      if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                      and node.name == name), None)
        if found is None:
            return f"no test named '{name}' in {str_path}"
        nodes = list(getattr(found, "body", []))
    return None


def _symbol_rules(source: str, symbols: list[str]) -> dict[str, str]:
    """Extract the `Rules:` docstring block of each imported top-level def/class."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    wanted = set(symbols)
    found: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if node.name not in wanted:
            continue
        block: list[str] = []
        for line in (ast.get_docstring(node) or "").splitlines():
            match = _RULES_START.match(line)
            if match and not block:
                block.append(match.group(1).strip())
            elif block:
                # Rules: the block ends at a blank line or at the message: channel.
                if not line.strip() or line.strip().startswith("message:"):
                    break
                block.append(line.strip())
        if block and any(block):
            found[node.name] = "\n".join(part for part in block if part)
    return found


def _scan_one(path: Path, project_root: Path, link: str = "one"):
    """Scan one file and return (info, root its deps are relative to).

    Rules:   Hooks run this before every edit: pass link="none" whenever only the header is needed.
    """
    from codedna_tool.cli import _get_extension, scan_file, scan_file_lang
    from codedna_tool.languages import get_adapter

    extension = _get_extension(path)
    if extension == ".py":
        return scan_file(path, project_root), project_root
    adapter = get_adapter(extension)
    if adapter is None:
        return None, project_root
    info = scan_file_lang(path, project_root, adapter, link)
    # Rules: non-Python imports resolve from their own package root (composer/npm/go module),
    # which in a monorepo is a subdirectory — walk up from the file until deps appear.
    if link != "none" and info.parseable and not info.deps:
        for candidate in path.parents:
            if candidate == project_root or project_root not in candidate.parents:
                break
            nested = scan_file_lang(path, candidate, adapter, "none")
            if nested.parseable and nested.deps:
                return nested, candidate
    return info, project_root


def _header_rules(path: Path, project_root: Path) -> Optional[str]:
    """Return the module-level rules text of a file, or None when it has no CodeDNA header."""
    from codedna_tool.audit import _declared_fields, _value

    info, _root = _scan_one(path, project_root, "none")
    if info is None or not info.parseable or not info.has_codedna:
        return None
    from codedna_tool.cli import _get_extension

    fields = _declared_fields(info, _get_extension(path))
    return _value(fields, "rules") if fields else None


def _notes(fields: dict[str, str], name: str) -> list[str]:
    """Return the entries of one header field, one item per line, without the field name."""
    lines = [re.sub(rf"^\s*{name}:\s*", "", line).strip() for line in fields.get(name, "").splitlines()]
    return [line for line in lines if line and line.lower() != "none"]


def context_report(root: Path, target: Path) -> dict[str, Any]:
    """Return what an agent must know before editing `target`: own rules + rules of its imports.

    Rules:   Direct imports only — transitive rules would bury the relevant ones.
             A dependency without a CodeDNA header is listed under `unannotated`, never dropped
             silently, so the agent knows that file's constraints are unknown.
    """
    from codedna_tool.audit import _declared_fields, _project_root
    from codedna_tool.cli import _get_extension
    from codedna_tool.languages.linker import reset_index

    reset_index()
    target = target.resolve()
    project_root = _project_root(root.resolve())
    report: dict[str, Any] = {
        "command": "context", "root": str(project_root), "file": str(target),
        "rules": "", "tests": [], "imports": [], "unannotated": [], "ok": False,
        "header": False, "related": [], "wiki": "", "messages": [],
    }
    if not target.is_file() or (project_root != target.parent and project_root not in target.parents):
        return report
    report["file"] = target.relative_to(project_root).as_posix()
    info, deps_root = _scan_one(target, project_root)
    if info is None or not info.parseable:
        return report
    report["ok"] = True
    str_rules_own = _header_rules(target, project_root)
    report["header"] = str_rules_own is not None
    str_rules_own = str_rules_own or ""
    report["rules"] = str_rules_own
    dict_fields = _declared_fields(info, _get_extension(target)) if report["header"] else {}
    report["related"] = _notes(dict_fields, "related")
    report["wiki"] = " ".join(_notes(dict_fields, "wiki"))
    report["messages"] = [m.strip("\"' ") for m in _notes(dict_fields, "message") if m.strip("\"' ")]
    if target.suffix == ".py":
        report["tests"] = python_docstring_links(target.read_text(encoding="utf-8", errors="replace"))
    else:
        report["tests"] = rule_test_links(str_rules_own)
    for dep, symbols in sorted(info.deps.items()):
        dep_path = (deps_root / dep).resolve()
        if not dep_path.is_file() or project_root not in dep_path.parents:
            continue
        dep_rel = dep_path.relative_to(project_root).as_posix()
        str_rules_dep = _header_rules(dep_path, project_root)
        if str_rules_dep is None:
            report["unannotated"].append(dep_rel)
            continue
        dict_symbol_rules: dict[str, str] = {}
        if dep_path.suffix == ".py" and symbols:
            dict_symbol_rules = _symbol_rules(
                dep_path.read_text(encoding="utf-8", errors="replace"), list(symbols))
        if str_rules_dep.strip().lower() in {"", "none"} and not dict_symbol_rules:
            continue
        list_str_tests = rule_test_links(str_rules_dep)
        for text in dict_symbol_rules.values():
            list_str_tests += [link for link in rule_test_links(text) if link not in list_str_tests]
        report["imports"].append({
            "path": dep_rel,
            "symbols": sorted(symbols),
            "rules": str_rules_dep,
            "symbol_rules": dict_symbol_rules,
            "tests": list_str_tests,
        })
    return report


def _indent(text: str, cap: Optional[int] = None) -> list[str]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if cap is not None and len(lines) > cap:
        return [*lines[:cap], f"(+{len(lines) - cap} more line(s) — read the file header)"]
    return lines


def render_context(report: dict[str, Any], limit: Optional[int] = None,
                   module_cap: int = _MODULE_RULE_LINES, symbol_cap: Optional[int] = None) -> str:
    """Render a context report as compact plain text for terminals and hook injection.

    Rules:   Symbol-level rules come before module rules: they are about what the caller uses.
             Every cap prints an explicit "(+N more …)" or "(truncated …)" line — never drop
             rule text silently, the agent must know there is more to read.
    """
    out = [f"CodeDNA Context — {report['file']}"]
    if not report["ok"]:
        out.append("NOT FOUND — pass a supported source file inside the project")
        return "\n".join(out)
    if report["rules"].strip().lower() not in {"", "none"}:
        out.append("RULES (this file)")
        out += ["  " + line for line in _indent(report["rules"])]
    if report["wiki"]:
        out.append(f"READ FIRST {report['wiki']} — notes a previous agent left for this file")
    if report["related"]:
        out.append("SAME LOGIC IN (no import, keep them consistent)")
        out += ["  " + line for line in report["related"][:_RELATED_LINES]]
    for item in report["imports"]:
        via = f" — you import: {', '.join(item['symbols'])}" if item["symbols"] else ""
        out.append(f"IMPORTS {item['path']}{via}")
        for symbol, text in item["symbol_rules"].items():
            lines = _indent(text, symbol_cap)
            out.append(f"  {symbol}(): {lines[0]}")
            out += ["    " + line for line in lines[1:]]
        if item["rules"].strip().lower() not in {"", "none"}:
            out += ["  " + line for line in _indent(item["rules"], module_cap)]
    if report["unannotated"]:
        out.append("NO HEADER (constraints unknown): " + ", ".join(report["unannotated"]))
    list_str_tests = list(report["tests"])
    for item in report["imports"]:
        list_str_tests += [link for link in item["tests"] if link not in list_str_tests]
    if list_str_tests:
        out.append("TESTS that prove these rules — run after editing")
        out += ["  " + link for link in list_str_tests]
    if report["messages"]:
        out.append("OPEN NOTES from previous agents — confirm into rules: or answer them")
        out += ["  " + line for line in report["messages"][-_MESSAGE_LINES:]]
    if len(out) == 1:
        out.append("No rules on this file or its direct imports.")
    text = "\n".join(out)
    if limit is not None and len(text) > limit:
        text = text[:limit].rsplit("\n", 1)[0] + f"\n(truncated — run `codedna context {report['file']}`)"
    return text


def hook_payload(root: Path, event: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Turn an agent pre-edit hook event into an additionalContext payload, or None to stay silent.

    Rules:   Silent (None) when there is nothing useful to add: unsupported file, new file,
             or no rules anywhere. A hook that always talks gets ignored by agents.
    """
    try:
        str_file = (event.get("tool_input") or {}).get("file_path") or ""
        if not str_file:
            return None
        target = Path(str_file)
        if not target.is_absolute():
            target = root / target
        report = context_report(root, target)
        if not report["ok"]:
            return None
        bool_has_rules = report["rules"].strip().lower() not in {"", "none"}
        if not (bool_has_rules or report["imports"] or report["tests"] or report["related"]
                or report["wiki"] or report["messages"]):
            return None
        return {"hookSpecificOutput": {
            "hookEventName": event.get("hook_event_name") or "PreToolUse",
            # Rules: the hook fires on every edit — keep it small; the CLI prints the full pack.
            "additionalContext": render_context(
                report, _HOOK_CHAR_LIMIT, _HOOK_MODULE_RULE_LINES, _HOOK_SYMBOL_RULE_LINES),
        }}
    except Exception:
        return None
