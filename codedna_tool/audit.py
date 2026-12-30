"""audit.py — Verify CodeDNA drift, impact, and installation health without writes.

exports: class AuditIssue | changed_files(project_root, base) | _FIELD_LINE | _REVIEW_FIELDS | _HEADER_SCAN_LINES | rules_review(project_root, rel) | unproven_callers(callers, target, infos, root) | prune_used_by(declared, target, infos, root) | verify_repository(root, extensions, exclude, changed_base, review_rules) | impact_report(root, query, extensions, exclude) | doctor_report(root) | _CLOSERS | _DECLARATION_WORDS | _RETURN_MARK | _BUILTIN_TYPES | merge_exports(declared, info)
used_by: codedna_tool/cli.py → _project_root, doctor_report, impact_report, merge_exports, prune_used_by, verify_repository
         codedna_tool/context.py → _declared_fields, _project_root, _value
         codedna_tool/hooks.py → _project_root
         codedna_tool/scan.py → _declared_fields, _project_root, _scan_repository, _value
         tests/test_audit.py → doctor_report, impact_report, verify_repository
         tests/test_context.py → verify_repository
         tests/test_hooks.py → doctor_report
         tests/test_linker.py → _scan_repository, verify_repository
         tests/test_refresh.py → verify_repository
         tests/test_refresh_in_place.py → merge_exports, verify_repository
         tests/test_scan.py → verify_repository
related: codedna_tool/cli.py — owns structural scanners and adapter registry
codedna_tool/context.py — owns ↳ rule→test link parsing; import it lazily (it imports this module)
rules:   Audit commands are strictly read-only and return structured data before rendering.
Error severities determine exit codes; warnings never silently become errors.
↳ tests/test_audit.py::test_review_rules_warns_only_when_body_outruns_header
verify MUST be clean right after `codedna init`: never report drift that refresh cannot fix.
↳ tests/test_audit.py::test_verify_is_clean_right_after_init
A caller without an import is an error only if unproven_callers() lets refresh drop it, else a warning.
↳ tests/test_refresh.py::TestLastCallerRemoved
rules_review is a git-blame REVIEW SIGNAL (body newer than rules:/agent: lines) — it is always
severity "warning" and must never be worded as "the rule is false".
--changed narrows what is REPORTED, not what is scanned: the import graph still needs every file.
Git is optional: outside a work tree emit one git_unavailable warning, never raise.
Read exports: entries only through _split_exports(): a `|` also appears in return types.
agent:   claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_langs | read capped used_by and BOM files; suffix resolution now lives in cli.build_used_by
message: "Semantic rule truth is intentionally out of scope until evidence/schema exists."
message: "@prev: still out of scope — rules_review only proves the body changed after rules:/agent: were last touched."
message: "block-comment template headers ({{!-- --}}, {{-- --}}) are written by init but not parsed by verify: false missing_header on Laravel and Express"
message: "--changed still pays a full scan; a persisted per-file scan cache is the next step for million-line repos."
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_features | doctor reports which agents have a CodeDNA hook
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_limits | scan through cli.scan_files, parallel on large repositories
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_lastcaller | unproven_callers: one criterion for verify and refresh when no importer is left
claude-opus-5-6 | anthropic | 2026-12-30 | s_20261230_inplace | merge_exports keeps hand-written signatures; unions and default exports are no longer stale
"""

from __future__ import annotations

import ast
import importlib.util
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional


@dataclass(frozen=True)
class AuditIssue:
    """One evidence-backed audit finding.

    Rules:   code is stable for automation; evidence explains observed versus expected state.
    """

    severity: str
    code: str
    path: str
    evidence: str

    def to_dict(self) -> dict[str, str]:
        """Return a JSON-serializable issue.

        Rules:   Field names are a public CLI contract and must remain stable.
        """
        return asdict(self)


def _project_root(target: Path) -> Path:
    """Find the repository boundary used to resolve cross-directory callers."""
    start = target if target.is_dir() else target.parent
    for candidate in (start, *start.parents):
        if (candidate / ".codedna").exists() or (candidate / ".git").exists():
            return candidate
    return start


def _git(project_root: Path, *args: str) -> Optional[str]:
    """Run one read-only git command; None means git cannot answer."""
    try:
        done = subprocess.run(["git", "-C", str(project_root), *args],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError:
        return None
    return done.stdout if done.returncode == 0 else None


def changed_files(project_root: Path, base: str = "HEAD") -> Optional[set[str]]:
    """Return project-relative paths changed since `base`, including uncommitted and untracked files.

    Rules:   Compare against the merge-base so a PR branch reports only its own edits.
             Deleted paths are included on purpose: headers that still declare them are stale.
             Return None (not an empty set) when git cannot answer.
    """
    merge_base = _git(project_root, "merge-base", base, "HEAD")
    str_ref_base = merge_base.strip() if merge_base and merge_base.strip() else base
    diff = _git(project_root, "diff", "--name-only", "--relative", str_ref_base)
    untracked = _git(project_root, "ls-files", "--others", "--exclude-standard")
    if diff is None or untracked is None:
        return None
    return {line.strip() for line in (diff + untracked).splitlines() if line.strip()}


_FIELD_LINE = re.compile(r"^\W*(exports|used_by|related|wiki|rules|agent|message):")
_REVIEW_FIELDS = {"rules", "agent", "message"}
_HEADER_SCAN_LINES = 200


def _header_layout(lines: list[str], is_python: bool) -> tuple[set[int], int]:
    """Return (1-based review line numbers, last header line) from raw source lines.

    Rules:   Review lines are the rules:/agent:/message: blocks only. exports:/used_by: are
             rewritten by `codedna refresh`, so they must not count as a human/agent review.
    """
    int_header_end = 0
    if is_python:
        try:
            tree = ast.parse("\n".join(lines))
            first = tree.body[0] if tree.body else None
            if isinstance(first, ast.Expr) and isinstance(getattr(first, "value", None), ast.Constant):
                int_header_end = first.end_lineno or 0
        except SyntaxError:
            int_header_end = 0
    review: set[int] = set()
    current: Optional[str] = None
    last_field_line = 0
    limit = int_header_end or min(len(lines), _HEADER_SCAN_LINES)
    for number, line in enumerate(lines[:limit], start=1):
        match = _FIELD_LINE.match(line)
        if match:
            current = match.group(1)
        elif current and not re.search(r"\w", line):
            # Rules: a line without any word character (blank, */, --}}, """) ends the field block.
            current = None
            continue
        elif not current:
            continue
        last_field_line = number
        if current in _REVIEW_FIELDS:
            review.add(number)
    return review, (int_header_end or last_field_line)


def _blame(project_root: Path, rel: str) -> Optional[list[tuple[str, int]]]:
    """Return (commit, committer_time) per line using whitespace-insensitive blame."""
    out = _git(project_root, "blame", "-w", "--porcelain", "--", rel)
    if out is None:
        return None
    times: dict[str, int] = {}
    per_line: list[str] = []
    current = ""
    for line in out.splitlines():
        if line.startswith("\t"):
            per_line.append(current)
        elif re.match(r"^[0-9a-f]{40} \d+ \d+", line):
            current = line.split(" ", 1)[0]
        elif line.startswith("committer-time "):
            times[current] = int(line.split(" ", 1)[1])
    return [(commit, times.get(commit, 0)) for commit in per_line]


def _python_symbols_at(source: str, numbers: set[int]) -> list[str]:
    """Name the top-level defs/classes (and methods) that contain the given lines."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    names: list[str] = []
    def visit(nodes, prefix: str) -> None:
        for node in nodes:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            span = range(node.lineno, (node.end_lineno or node.lineno) + 1)
            if not any(number in span for number in numbers):
                continue
            if isinstance(node, ast.ClassDef):
                before = len(names)
                visit(node.body, f"{node.name}.")
                if len(names) == before:
                    names.append(node.name)
            else:
                names.append(prefix + node.name)
    visit(tree.body, "")
    return names


def rules_review(project_root: Path, rel: str) -> Optional[str]:
    """Return evidence when body lines are newer than the file's rules:/agent: lines, else None.

    Rules:   A protocol-compliant edit appends an agent: line (or edits rules:) in the same
             commit, so the header keeps pace with the body. Body commits that never touched
             those lines mean nobody re-confirmed the rules — report that, never "rule is wrong".
             Uncommitted lines blame to the all-zero commit: an unstaged body edit without a
             matching header edit is reported too, which is what a pre-commit gate needs.
    """
    path = project_root / rel
    try:
        source = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None
    lines = source.splitlines()
    review_numbers, int_header_end = _header_layout(lines, path.suffix == ".py")
    if not review_numbers:
        return None
    blame = _blame(project_root, rel)
    if blame is None or len(blame) < len(lines):
        return None
    set_commits_review = {blame[number - 1][0] for number in review_numbers}
    int_time_review = max(blame[number - 1][1] for number in review_numbers)
    # Rules: a commit that touched BOTH header and body is a reviewed commit — skip its lines.
    stale = {
        number: blame[number - 1]
        for number in range(int_header_end + 1, len(lines) + 1)
        if lines[number - 1].strip()
        and blame[number - 1][0] not in set_commits_review
        and blame[number - 1][1] > int_time_review
    }
    if not stale:
        return None
    from datetime import datetime, timezone

    def label(commit: str, stamp: int) -> str:
        if set(commit) == {"0"}:
            return "uncommitted"
        return f"{commit[:7]} {datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()}"

    review_commit = max(((blame[n - 1][1], blame[n - 1][0]) for n in review_numbers))
    latest = max((stamp, commit) for commit, stamp in stale.values())
    evidence = (
        f"{len(stale)} body line(s) from {len({c for c, _ in stale.values()})} commit(s) are newer than "
        f"rules:/agent: (last touched {label(review_commit[1], review_commit[0])}); "
        f"latest body change {label(latest[1], latest[0])}"
    )
    if path.suffix == ".py":
        symbols = _python_symbols_at(source, set(stale))
        if symbols:
            extra = f" (+{len(symbols) - 5} more)" if len(symbols) > 5 else ""
            evidence += f"; symbols: {', '.join(symbols[:5])}{extra}"
    return evidence + "; re-read rules: and append an agent: line to confirm"


def _scan_repository(root: Path, extensions: Optional[list[str]], exclude: list[str]):
    from codedna_tool.cli import (
        _auto_detect_extensions,
        _normalize_extensions,
        build_used_by,
        collect_files,
        _read_codedna_excludes,
        scan_files,
    )
    from codedna_tool.languages.linker import reset_index

    reset_index()
    project_root = _project_root(root)
    # Rules: repository exclusions apply even when an agent verifies a subdirectory.
    effective_exclude = list(dict.fromkeys([*exclude, *_read_codedna_excludes(project_root)]))
    normalized = _normalize_extensions(extensions) if extensions else _auto_detect_extensions(project_root)
    paths = []
    for extension in normalized:
        for path in collect_files(project_root, effective_exclude, extensions=[extension]):
            paths.append(path)
    infos = {info.rel: info for info in scan_files(paths, project_root) if info.parseable}
    used_by = build_used_by(infos)
    selected = {
        rel for rel, info in infos.items()
        if info.path == root or (root.is_dir() and root in info.path.parents)
    }
    return infos, used_by, normalized, selected


def _declared_fields(info, extension: str) -> dict[str, str]:
    from codedna_tool.cli import _parse_existing_docstring, _parse_lang_header
    from codedna_tool.languages import get_adapter

    if extension == ".py":
        return _parse_existing_docstring(info.docstring or "")
    adapter = get_adapter(extension)
    if adapter is None:
        return {}
    source = info.path.read_text(encoding="utf-8-sig", errors="replace")
    native_fields = adapter.parse_codedna_fields(source)
    if native_fields is not None:
        return native_fields
    return _parse_lang_header(source, adapter.comment_prefix) or {}


def _value(fields: dict[str, str], name: str) -> str:
    raw = fields.get(name, "")
    prefix = name + ":"
    return raw[len(prefix):].strip() if raw.startswith(prefix) else raw.strip()


_CLOSERS = {")": "(", "]": "[", "}": "{", ">": "<"}
# Words written before an exported name: "default function calc(a)", "class Price".
_DECLARATION_WORDS = re.compile(
    r"^(?:(?:export|default|declare|abstract|async|class|function\*?|const|let|var|type|interface|enum)\s+)+(?=[\w$])")
_RETURN_MARK = re.compile(r"->|→|=>|(?<!:):(?!:)")
_BUILTIN_TYPES = frozenset(
    "None str int float bool bytes dict list set tuple frozenset object complex type callable iterable self static "
    "string number boolean null undefined void any unknown never bigint symbol array mixed false true nil".split())


def _split_top_level(text: str, separators: str) -> list[tuple[str, str]]:
    """Split outside brackets and return (separator before the piece, piece) pairs.

    Rules:   `->` and `=>` are arrows, not closing brackets. Unbalanced text is split everywhere
             rather than swallowed into one piece.
    """
    for brackets in ("([{<", "([{"):
        stack: list[str] = []
        pieces = [["", ""]]
        for index, char in enumerate(text):
            if char in brackets:
                stack.append(char)
            elif _CLOSERS.get(char) in stack and not (char == ">" and text[index - 1:index] in {"-", "="}):
                while stack.pop() != _CLOSERS[char]:
                    pass
            if char in separators and not stack:
                pieces.append([char, ""])
            else:
                pieces[-1][1] += char
        if not stack:
            return [(separator, piece.strip()) for separator, piece in pieces]
    parts = re.split(f"([{re.escape(separators)}])", text)
    return [("", parts[0].strip()), *((sep, part.strip()) for sep, part in zip(parts[1::2], parts[2::2]))]


def _export_name(entry: str) -> str:
    """Return the bare name of one exports: entry, without declaration words, signature or note."""
    text = _DECLARATION_WORDS.sub("", entry.strip())
    text = re.split(r"\(|\s+(?:->|→|=>|—|–|-|=)\s|\n|(?<!:):(?!:)", text, maxsplit=1)[0]
    return text.strip()


def _looks_like_type(piece: str, type_words: set[str]) -> bool:
    """Tell whether a piece after a return annotation continues a union such as `dict | None`.

    Rules:   Only unmistakable types: an UPPER_CASE or snake_case word is an export, and hiding a
             removed one here would hide real drift.
             ↳ tests/test_refresh_in_place.py::test_removed_export_after_a_union_is_still_reported
    """
    word = re.split(r"\s+(?:[(—–-])", piece, maxsplit=1)[0]
    return (word in _BUILTIN_TYPES or word in type_words
            or re.fullmatch(r"[A-Z]|[A-Z]\w*[a-z]\w*|[a-z]\w*(\.\w+)+|[\"'\d].*|[\w.$]+(<.*>|\[.*\])(\[\])*",
                            word, re.DOTALL) is not None)


def _split_exports(value: str, info) -> list[str]:
    """Split an exports: value into entries, keeping union types and wrapped notes whole.

    Rules:   A `|` separates two exports unless it continues a return type; a name the file really
             exports always starts an entry. Wrapped text joins the entry above it.
    """
    known = {_export_name(entry) for entry in info.exports}
    type_words = set(re.findall(r"\w+", " ".join(info.exports))) - known
    value = re.sub(r"\s*\|\s*\n\s*|\s*\n\s*\|\s*", " | ", value)
    entries: list[str] = []
    for separator, piece in _split_top_level(value, "|\n"):
        if not piece:
            continue
        if entries and _export_name(piece) not in known:
            if separator == "|" and _RETURN_MARK.search(entries[-1]) and _looks_like_type(piece, type_words):
                entries[-1] += f" | {piece}"
                continue
            bare = _DECLARATION_WORDS.sub("", piece)
            if separator == "\n" and bare == piece and not re.match(r"[\w$.:]+(\(|$)|\(\+", piece):
                entries[-1] += f"\n{piece}"
                continue
        entries.append(piece)
    return entries


def _declared_name(entry: str, info, known: set[str]) -> str:
    """Return the export an entry stands for, resolving the default export.

    Rules:   An unnamed default export (`export default {...}`) has no name to compare, so any
             "default ..." entry stands for it; a named one is compared by name.
             ↳ tests/test_refresh_in_place.py::test_wrong_default_export_is_still_stale
    """
    name = _export_name(entry)
    if info.default_export == "default" and name not in known and re.match(r"(export\s+)?default\b", entry):
        return "default"
    return name


def _valid_names(info) -> set[str]:
    """Return every name a header may declare, including those it does not have to declare."""
    names = {_export_name(entry) for entry in info.exports}
    if info.path.suffix == ".py":
        names |= _python_symbols(info.path)[0]
    if info.default_export:
        names |= {"default", info.default_export}
    return names


def _parameter_names(entry: str) -> list[str]:
    """Return the parameters of a Python entry the way cli.scan_file lists them."""
    inner = _split_top_level(entry.replace("(", "\0", 1).split("\0", 1)[-1] + "\n", ")")[0][1]
    names: list[str] = []
    for _, parameter in _split_top_level(inner, ","):
        if parameter == "/":
            names = []
        elif parameter.startswith("*"):
            break
        elif parameter:
            names.append(re.split(r"[:=\s]", parameter, maxsplit=1)[0])
    return [name for name in names if name not in {"self", "cls"}]


def _describes(declared: str, actual: str, python: bool) -> bool:
    """Tell whether a hand-written entry still agrees with what the parser can see."""
    if "(" not in actual:
        return True
    if "(" not in declared:
        return False
    if python:
        return _parameter_names(declared) == _parameter_names(actual)
    declared, actual = (re.sub(r"\s+", "", _DECLARATION_WORDS.sub("", text)) for text in (declared, actual))
    note = declared[len(actual):]
    return declared.startswith(actual) and (actual.endswith(")") or not note or note[0] in "—–-")


def merge_exports(declared: str, info) -> str:
    """Return the exports: value refresh writes: the declared text, corrected only where the code disagrees.

    Rules:   Entries that still hold keep their text word for word (signature, return type, default):
             the parser often sees only a bare name. Removed names go, new ones are appended.
             With no export visible to the parser the declared value is kept.
             ↳ tests/test_refresh_in_place.py::test_signatures_and_default_export_are_kept
    """
    from codedna_tool.cli import _EXPORTS_CAP, _fmt_exports

    entries = _split_exports(declared, info)
    if entries and _export_name(entries[0]) == "none":  # e.g. "none (entry point)"
        entries = []
    if not info.exports:
        return declared or "none"
    if not entries:
        return _fmt_exports(info.exports)
    valid = _valid_names(info)
    python = info.path.suffix == ".py"
    pending = list(info.exports)
    entries = [entry for entry in entries if not entry.startswith("(+")]
    chosen: dict[int, str] = {}  # position in entries -> actual entry it describes
    for exact in (True, False):  # overloads share a name: identical text claims its own entry first
        for index, entry in enumerate(entries):
            if index in chosen:
                continue
            name = _declared_name(entry, info, valid)
            match = next((actual for actual in pending
                          if (entry == actual if exact else _export_name(actual) == name)), None)
            if match is not None:
                chosen[index] = match
                pending.remove(match)
    exported = {_export_name(actual) for actual in info.exports}
    kept: list[str] = []
    for index, entry in enumerate(entries):
        if index in chosen:
            kept.append(entry if _describes(entry, chosen[index], python) else chosen[index])
        elif (name := _declared_name(entry, info, valid)) in valid and name not in exported:
            kept.append(entry)
    if kept == entries and not pending and "(+" not in declared:
        return declared
    # Rules: declared entries stay first even above the cap, so a second refresh changes nothing.
    return _fmt_exports(kept + pending, max(_EXPORTS_CAP, len(kept)), "\n" if "\n" in declared else " | ")


def _python_symbols(path: Path) -> tuple[set[str], set[str]]:
    """Return every resolvable symbol and required public module exports."""
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    all_names: set[str] = set()
    public_names: set[str] = set()
    def visit_statements(nodes: list[ast.stmt]) -> None:
        """Inspect module control flow without treating nested locals as exports."""
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                all_names.add(node.name)
                if not node.name.startswith("_"):
                    public_names.add(node.name)
                if isinstance(node, ast.ClassDef):
                    for child in node.body:
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            all_names.add(f"{node.name}.{child.name}")
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        all_names.add(target.id)
                        if target.id.isupper() and not target.id.startswith("_"):
                            public_names.add(target.id)
            elif isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With,
                                   ast.AsyncWith, ast.Try)):
                visit_statements(node.body)
                # Rules: With/AsyncWith have no orelse — reading it directly crashed verify.
                visit_statements(getattr(node, "orelse", []))
                if isinstance(node, ast.Try):
                    for handler in node.handlers:
                        visit_statements(handler.body)
                    visit_statements(node.finalbody)

    visit_statements(tree.body)
    return all_names, public_names


def _declared_caller_paths(value: str) -> set[str]:
    paths = set()
    for line in value.splitlines():
        caller = line.split("→", 1)[0].replace("[cascade]", "").strip()
        if caller and not caller.startswith(("none", "(+")):
            paths.add(caller)
    return paths


def _reference_text(path: Path) -> str:
    """Return the text in which a caller could still name a file without a resolved import.

    Rules:   Python imports are resolved exactly, so only import lines and strings (dynamic
             imports, settings) count there, never docstrings. Other languages: the whole text.
    """
    source = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix != ".py":
        return source
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return source
    prose = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    parts = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            parts.append(ast.unparse(node))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
            parts.append(node.value)
    return "\n".join(parts)


def unproven_callers(callers: set[str], target, infos: dict, root: Path) -> set[str]:
    """Return the declared callers that the sources cannot disprove.

    Rules:   refresh keeps these and verify only warns about them: MUST stay the one criterion for both.
             Disproved means: the caller was scanned and does not refer to this file or its exports, or git
             shows it was deleted. Prose, external and excluded callers can only be judged by a reader.
             ↳ tests/test_refresh.py::TestLastCallerRemoved
    """
    stem = target.path.name.split(".", 1)[0]
    names = {target.path.parent.name if stem in {"__init__", "index", "mod", "lib"} else stem}
    for export in target.exports:
        names.update(re.findall(r"\w+", export.split("(", 1)[0])[-1:])
    mentions = re.compile(r"\b(?:" + "|".join(sorted(map(re.escape, names - {""}))) + r")\b")
    kept = set()
    for caller in callers:
        matches = [rel for rel in infos if rel == caller or rel.endswith("/" + caller)]
        if matches:
            if any(mentions.search(_reference_text(infos[rel].path)) for rel in matches):
                kept.add(caller)
        elif re.search(r"\s", caller) or not re.search(r"\.\w+$", caller) or (root / caller).exists():
            kept.add(caller)
        else:
            pathspec = f":(glob)**/{caller}"
            present = [rel for rel in (_git(root, "ls-files", "--", pathspec) or "").splitlines()
                       if (root / rel).exists()]
            if present or not (_git(root, "log", "-1", "--format=%h", "--", pathspec) or "").strip():
                kept.add(caller)
    return kept


def prune_used_by(declared: str, target, infos: dict, root: Path) -> str:
    """Return a used_by value without disproved callers, for a file with no importer left.

    Rules:   Return "none" only when no declared caller survives; keep surviving lines word for word.
    """
    callers = _declared_caller_paths(declared)
    if not callers:  # e.g. "none (entry-point script)"
        return declared
    kept = unproven_callers(callers, target, infos, root)
    lines = [line.strip() for line in declared.splitlines() if _declared_caller_paths(line) & kept]
    return "\n         ".join(lines) or "none"


def _resolve_declared_callers(declared: set[str], actual: set[str]) -> set[str]:
    """Resolve headers generated from a package subroot against repo-relative paths."""
    resolved = set()
    for caller in declared:
        suffix_matches = [path for path in actual if path == caller or path.endswith("/" + caller)]
        resolved.add(suffix_matches[0] if len(suffix_matches) == 1 else caller)
    return resolved


def _python_caller_imports(caller: Path, target_rel: str) -> bool:
    """Confirm a package-root-relative import when the global scanner cannot resolve it."""
    target_module = target_rel.removesuffix("/__init__.py").removesuffix(".py")
    tree = ast.parse(caller.read_text(encoding="utf-8-sig"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported = node.module.replace(".", "/")
            if target_module == imported or target_module.endswith("/" + imported):
                return True
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imported = alias.name.replace(".", "/")
                if target_module == imported or target_module.endswith("/" + imported):
                    return True
    return False


def _mentions(paths: set[str], changed: set[str]) -> set[str]:
    """Keep the paths that name a changed file, accepting package-subroot suffix forms."""
    return {
        path for path in paths
        if any(item == path or item.endswith("/" + path) for item in changed)
    }


def verify_repository(root: Path, extensions: Optional[list[str]] = None,
                      exclude: Optional[list[str]] = None,
                      changed_base: Optional[str] = None,
                      review_rules: bool = False) -> dict[str, Any]:
    """Compare declared structural fields with current source structure.

    Rules:   Verify exports, used_by and the EXISTENCE of ↳ rule→test links; never claim
             semantic rules are true or that a linked test passes.
             Every failure includes current and expected evidence and performs no writes.
             changed_base: changed files get the full audit; unchanged files are audited only
             for used_by entries that involve a changed file, so legacy drift stays silent.
             review_rules adds warnings only; `ok` and the exit code depend on errors alone.
    """
    from codedna_tool.cli import _get_extension
    from codedna_tool.context import check_rule_test_link, python_docstring_links, rule_test_links

    infos, used_by, normalized, selected = _scan_repository(root, extensions, exclude or [])
    project_root = _project_root(root)
    issues: list[AuditIssue] = []
    files_checked = 0
    changed: Optional[set[str]] = None
    bool_git_missing = False
    if changed_base is not None:
        changed = changed_files(project_root, changed_base)
        if changed is None:
            bool_git_missing = True
    if review_rules and not bool_git_missing and _git(project_root, "rev-parse", "--git-dir") is None:
        bool_git_missing = True
    if bool_git_missing:
        # Rules: degrade to a full structural verify instead of silently checking nothing.
        issues.append(AuditIssue("warning", "git_unavailable", ".",
                                 "git could not answer; --changed/--review-rules were ignored"))
        review_rules = False
    for rel in sorted(selected):
        info = infos[rel]
        extension = _get_extension(info.path)
        # Rules: coverage belongs to `codedna check`; verify only audits existing CodeDNA headers.
        if not info.has_codedna:
            continue
        bool_is_changed = changed is None or rel in changed
        list_str_links_touching: list[str] = []
        if not bool_is_changed:
            fields = _declared_fields(info, extension)
            declared_touching = _mentions(_declared_caller_paths(_value(fields, "used_by")), changed)
            # Rules: a deleted/renamed test must surface on the unchanged file whose rule links it.
            list_str_links_touching = [
                link for link in rule_test_links(_value(fields, "rules"))
                if link.split("::", 1)[0] in changed
            ]
            if (not declared_touching and not list_str_links_touching
                    and not (set(used_by.get(rel, {})) & changed)):
                continue
        files_checked += 1
        fields = _declared_fields(info, extension)
        if not fields:
            issues.append(AuditIssue("error", "missing_header", rel, "No CodeDNA L1 header found"))
            continue
        declared_exports = _value(fields, "exports")
        declared_used_by = _value(fields, "used_by")
        valid_names = _valid_names(info)
        # Rules: verify compares classes, not their methods: "A::b" stands for "A".
        declared_names = {_declared_name(entry, info, valid_names).split("::", 1)[0] for entry in
                          _split_exports(declared_exports, info)} - {"", "none"}
        capped = "(+" in declared_exports
        if extension == ".py":
            public_names = _python_symbols(info.path)[1]
            stale = declared_names - valid_names
            # Rules: require only what init/refresh can write (info.exports). Names defined under
            # if/try are valid when declared, but demanding them is drift refresh cannot fix.
            required_names = public_names & {_export_name(entry) for entry in info.exports}
            missing = set() if capped else required_names - declared_names
        else:
            actual_names = {_export_name(entry).split("::", 1)[0] for entry in info.exports}
            stale = declared_names - {name.split("::", 1)[0] for name in valid_names}
            # Rules: "(+N more)" means the header was capped on purpose — absence is not drift.
            missing = set() if capped else actual_names - declared_names
        if bool_is_changed and (stale or missing):
            issues.append(AuditIssue(
                "error", "export_drift", rel,
                f"stale={sorted(stale)!r}; missing={sorted(missing)!r}",
            ))
        actual_callers = set(used_by.get(rel, {}))
        raw_declared_callers = _declared_caller_paths(declared_used_by)
        for caller in raw_declared_callers - actual_callers:
            matches = [candidate for candidate in infos
                       if candidate == caller or candidate.endswith("/" + caller)]
            if len(matches) == 1 and _get_extension(infos[matches[0]].path) == ".py":
                if _python_caller_imports(infos[matches[0]].path, rel):
                    actual_callers.add(matches[0])
        declared_callers = _resolve_declared_callers(
            raw_declared_callers, actual_callers,
        )
        stale_callers = declared_callers - actual_callers
        # Rules: a "(+N more" line means the list was capped on purpose, as for exports.
        missing_callers = set() if "(+" in declared_used_by else actual_callers - declared_callers
        if not bool_is_changed:
            stale_callers = _mentions(stale_callers, changed)
            missing_callers &= changed
        if stale_callers and not actual_callers:
            # Rules: refresh keeps these on purpose, so they MUST NOT be an error.
            unproven = unproven_callers(stale_callers, info, infos, project_root)
            stale_callers -= unproven
            if unproven:
                issues.append(AuditIssue(
                    "warning", "used_by_unproven", rel,
                    f"no import found, check by hand: {sorted(unproven)!r}",
                ))
        if stale_callers or missing_callers:
            issues.append(AuditIssue(
                "error", "used_by_drift", rel,
                f"stale={sorted(stale_callers)!r}; missing={sorted(missing_callers)!r}",
            ))
        if not bool_is_changed:
            list_str_links = list_str_links_touching
        elif extension == ".py":
            list_str_links = python_docstring_links(
                info.path.read_text(encoding="utf-8-sig", errors="replace"))
        else:
            list_str_links = rule_test_links(_value(fields, "rules"))
        for link in list_str_links:
            str_reason = check_rule_test_link(project_root, link)
            if str_reason:
                issues.append(AuditIssue("error", "rule_test_missing", rel,
                                         f"{link} — {str_reason}; fix the link or restore the test"))
        if review_rules and bool_is_changed and _value(fields, "rules").lower() not in {"", "none"}:
            evidence = rules_review(project_root, rel)
            if evidence:
                issues.append(AuditIssue("warning", "rules_review", rel, evidence))
    list_dict_issues = [issue.to_dict() for issue in issues]
    report: dict[str, Any] = {
        "command": "verify",
        "root": str(root),
        "extensions": normalized,
        "files_checked": files_checked,
        "issues": list_dict_issues,
        "ok": not any(issue["severity"] == "error" for issue in list_dict_issues),
    }
    if changed is not None:
        report["changed_base"] = changed_base
        report["changed_files"] = sorted(changed)
    return report


def impact_report(root: Path, query: str, extensions: Optional[list[str]] = None,
                  exclude: Optional[list[str]] = None) -> dict[str, Any]:
    """Return transitive dependants and rules for a file or exported symbol.

    Rules:   Query matches an exact repo-relative path first, then exported symbol text.
             Traverse used_by breadth-first and never report the same file twice.
    """
    from codedna_tool.cli import _get_extension

    infos, used_by, normalized, _selected = _scan_repository(root, extensions, exclude or [])
    roots = [query] if query in infos else [
        rel for rel, info in infos.items()
        if any(query == export or query in export for export in info.exports)
    ]
    roots = sorted(set(roots))
    queue = list(roots)
    seen = set(roots)
    dependants: list[dict[str, Any]] = []
    while queue:
        current = queue.pop(0)
        for caller, symbols in sorted(used_by.get(current, {}).items()):
            if caller in seen:
                continue
            seen.add(caller)
            queue.append(caller)
            dependants.append({"path": caller, "via": current, "symbols": symbols})
    rules = {}
    for rel in roots:
        fields = _declared_fields(infos[rel], _get_extension(infos[rel].path))
        rules[rel] = _value(fields, "rules") or "none"
    return {
        "command": "impact",
        "root": str(root),
        "query": query,
        "extensions": normalized,
        "matches": roots,
        "rules": rules,
        "dependants": dependants,
        "ok": bool(roots),
    }


def doctor_report(root: Path) -> dict[str, Any]:
    """Inspect local CodeDNA installation and advertised runtime capabilities.

    Rules:   Missing manifest or core adapter dependency is an error; optional hooks and
             CI integration are warnings because CodeDNA can operate without them.
    """
    from codedna_tool.languages import SUPPORTED_EXTENSIONS

    checks: list[dict[str, str]] = []

    def add(status: str, code: str, evidence: str) -> None:
        checks.append({"status": status, "code": code, "evidence": evidence})

    manifest = root / ".codedna"
    add("ok" if manifest.exists() else "error", "manifest",
        str(manifest) if manifest.exists() else ".codedna is missing")
    required_modules = (
        "tree_sitter", "tree_sitter_typescript", "tree_sitter_go", "tree_sitter_php",
        "tree_sitter_java", "tree_sitter_rust", "tree_sitter_c_sharp",
        "tree_sitter_ruby", "tree_sitter_kotlin",
    )
    missing = [name for name in required_modules if importlib.util.find_spec(name) is None]
    add("error" if missing else "ok", "adapter_dependencies",
        "missing: " + ", ".join(missing) if missing else f"{len(SUPPORTED_EXTENSIONS)} extensions registered")
    hook = root / ".git" / "hooks" / "pre-commit"
    add("ok" if hook.exists() else "warning", "pre_commit_hook",
        str(hook) if hook.exists() else "optional pre-commit hook is not installed")
    from codedna_tool.hooks import installed_hooks

    agents = installed_hooks(root)
    add("ok" if agents else "warning", "agent_hooks",
        "rules are shown to: " + ", ".join(agents) if agents
        else "no agent hook here; run `codedna install` so agents see the rules while they work")
    workflow = root / ".github" / "workflows" / "ci.yml"
    add("ok" if workflow.exists() else "warning", "ci",
        str(workflow) if workflow.exists() else "no .github/workflows/ci.yml found")
    gitignore = root / ".gitignore"
    ignored = gitignore.exists() and ".codedna.lock" in gitignore.read_text(encoding="utf-8", errors="replace")
    add("ok" if ignored else "warning", "lock_ignore",
        ".codedna.lock ignored" if ignored else "add .codedna.lock to .gitignore")
    return {
        "command": "doctor",
        "root": str(root),
        "checks": checks,
        "ok": not any(check["status"] == "error" for check in checks),
    }
