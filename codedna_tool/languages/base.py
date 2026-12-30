"""base.py — Abstract base class for CodeDNA v0.9 language adapters.

exports: repo_relative(candidate, repo_root) | parse_codedna_comment_header(source, comment_prefix) | _BLOCK_COMMENTS | parse_block_header(source, block) | refresh_block_header(source, block, exports, used_by) | class LangFuncInfo | class LangFileInfo | class LanguageAdapter | rewrite_structural_fields(text, exports, used_by, marks) | refresh_comment_header(source, fields, comment_prefix, exports, used_by) | is_field_text(name, current, seen)
used_by: codedna_tool/cli.py → LangFileInfo, is_field_text, parse_codedna_comment_header, refresh_comment_header, rewrite_structural_fields
         codedna_tool/languages/__init__.py → LanguageAdapter
         codedna_tool/languages/_treesitter.py → LanguageAdapter
         codedna_tool/languages/_ts_csharp.py → LangFileInfo, LangFuncInfo
         codedna_tool/languages/_ts_go.py → LangFileInfo, LangFuncInfo
         codedna_tool/languages/_ts_java.py → LangFileInfo, LangFuncInfo
         codedna_tool/languages/_ts_kotlin.py → LangFileInfo, LangFuncInfo
         codedna_tool/languages/_ts_php.py → LangFileInfo, LangFuncInfo
         codedna_tool/languages/_ts_ruby.py → LangFileInfo, LangFuncInfo, repo_relative
         codedna_tool/languages/_ts_rust.py → LangFileInfo, LangFuncInfo
         codedna_tool/languages/_ts_typescript.py → LangFileInfo, LangFuncInfo
         codedna_tool/languages/axl.py → LangFileInfo, LanguageAdapter
         codedna_tool/languages/blade.py → LangFileInfo, LanguageAdapter
         codedna_tool/languages/csharp.py → LangFileInfo, LangFuncInfo, LanguageAdapter
         codedna_tool/languages/erb.py → LangFileInfo, LanguageAdapter
         codedna_tool/languages/go.py → LangFileInfo, LanguageAdapter
         codedna_tool/languages/handlebars.py → LangFileInfo, LanguageAdapter
         codedna_tool/languages/java.py → LangFileInfo, LangFuncInfo, LanguageAdapter
         codedna_tool/languages/jinja.py → LangFileInfo, LanguageAdapter
         codedna_tool/languages/php.py → LangFileInfo, LangFuncInfo, LanguageAdapter
         (+8 more, full list: codedna impact <this file>)
rules:   All adapters must be stateless (no instance state).
Resolved import paths MUST go through repo_relative() — an uncollapsed `..` loses the graph edge.
extract_info() must never raise — return empty defaults on failure.
inject_header() must be idempotent: if header already present, return source unchanged.
parse_codedna_comment_header() is the single parser for check, verify, refresh, and wiki.
_build_header_lines() MUST emit agent: with 5 fields: model-id | provider | YYYY-MM-DD | session_id | narrative.
Never change the field order in _build_header_lines() — downstream validators parse by position.
agent:   claude-opus | anthropic | 2026-09-03 | s_20260903_singleline_block | single-line /** */ no longer leaves parse_codedna_comment_header in block mode (refresh deleted code)
composer | cursor | 2026-09-06 | s_20260906_php_mixed | has_codedna_header scans full source (no 16KB cut) to prevent PHP mixed-file duplicates
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_scan | add repo_relative(): one place that collapses `..` in resolved import paths
message:
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_langs | shared parser and refresher for template block-comment headers
claude-opus-5-6 | anthropic | 2026-12-30 | s_20261230_inplace | rewrite_structural_fields: one in-place header writer for every language; repeated fields accumulate
"""

from __future__ import annotations

import os
import re

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path


def repo_relative(candidate: Path, repo_root: Path) -> str | None:
    """Return the canonical repo-relative path of a resolved import, or None outside the repo.

    Rules:   Collapse `..` before comparing: `src/a/../types.ts` is not a key of the import graph,
             so the edge would be lost silently. Normalise textually — resolving symlinks could
             move the file outside repo_root.
    """
    try:
        return str(Path(os.path.normpath(candidate)).relative_to(os.path.normpath(repo_root)))
    except ValueError:
        return None


def is_field_text(name: str, current: str | None, seen) -> bool:
    """Tell whether a line starting with a field name is really text of the current field.

    Rules:   Shared by every parser and by rewrite_structural_fields(), which MUST agree. A second
             exports:/used_by: below rules:, agent: and the like is a sentence, so refresh keeps it.
             ↳ tests/test_refresh_in_place.py::test_rule_text_that_starts_like_a_field_is_kept
    """
    structural = ("exports", "used_by")
    return name in structural and name in seen and bool(current) and current not in structural


def parse_codedna_comment_header(source: str, comment_prefix: str) -> dict[str, str] | None:
    """Parse a comment-carried CodeDNA L1 header and its source range.

    Rules:   This is the canonical parser used by coverage, verify, refresh, and wiki.
             Accept //, #, /*, /**, optional leading *, and unprefixed lines inside
             a block comment; never treat unprefixed source outside a block as fields.
             Repeated fields accumulate in order: overwriting hid all but the last rules: line.
             A blank line ends exports:/used_by:, as in rewrite_structural_fields().
             ↳ tests/test_refresh_in_place.py::test_every_repeated_rule_reaches_the_reader
    """
    fields: dict[str, str] = {}
    current_field: str | None = None
    current_lines: list[str] = []
    header_started = False
    in_block = False
    header_line_indices: list[int] = []
    pending_open_idx: int | None = None
    field_names = ("exports:", "used_by:", "related:", "wiki:",
                   "rules:", "agent:", "message:")

    def store() -> None:
        if current_field:
            previous = [fields[current_field]] if current_field in fields else []
            fields[current_field] = "\n".join([*previous, *current_lines])

    for int_line_index, str_line_raw in enumerate(source.splitlines()):
        str_line_stripped = str_line_raw.strip()
        bool_block_opener = str_line_stripped.startswith(("/**", "/*"))
        if bool_block_opener:
            str_content = str_line_stripped[3 if str_line_stripped.startswith("/**") else 2:].strip()
            # Single-line block comment (`/** foo */`): never enter in_block,
            # otherwise every later code line is read as comment content and a
            # stray " — " or `agent:` in source becomes a phantom header that
            # refresh then overwrites — deleting real code.
            if len(str_line_stripped) > 2 and str_content.endswith("*/"):
                str_content = str_content[:-2].strip()
                in_block = False
            else:
                in_block = True
            if not header_started:
                pending_open_idx = int_line_index
        elif in_block and str_line_stripped.endswith("*/"):
            str_content = str_line_stripped[:-2].strip()
            if str_content.startswith("*"):
                str_content = str_content[1:].strip()
            if header_started:
                header_line_indices.append(int_line_index)
            in_block = False
            if not str_content:
                break
        elif in_block:
            str_content = str_line_stripped[1:].strip() if str_line_stripped.startswith("*") else str_line_stripped
        elif comment_prefix and str_line_stripped.startswith(comment_prefix):
            str_content = str_line_stripped[len(comment_prefix):].strip()
        elif str_line_stripped.startswith("//"):
            str_content = str_line_stripped[2:].strip()
        elif str_line_stripped.startswith("#"):
            str_content = str_line_stripped[1:].strip()
        else:
            if header_started:
                break
            continue

        if not header_started:
            if any(str_content.startswith(str_field) for str_field in field_names):
                header_started = True
                fields["first_line"] = ""
            elif " — " in str_content:
                header_started = True
                fields["first_line"] = str_content
                if pending_open_idx is not None:
                    header_line_indices.append(pending_open_idx)
                header_line_indices.append(int_line_index)
                continue
            else:
                continue
            if pending_open_idx is not None:
                header_line_indices.append(pending_open_idx)

        header_line_indices.append(int_line_index)
        for str_field_name in field_names:
            if (str_content.startswith(str_field_name)
                    and not is_field_text(str_field_name[:-1], current_field, fields)):
                store()
                current_field = str_field_name.rstrip(":")
                current_lines = [str_content]
                break
        else:
            if current_field and str_content:
                current_lines.append(str_content)
            elif current_field in ("exports", "used_by"):
                store()
                current_field = None

    store()
    if not any(str_field in fields for str_field in
               ("exports", "used_by", "related", "wiki", "rules", "agent", "message")):
        return None
    fields["_header_start"] = str(min(header_line_indices)) if header_line_indices else "0"
    fields["_header_end"] = str(max(header_line_indices)) if header_line_indices else "0"
    return fields


# Template comments are one block, not one prefix per line: {prefix: (opener, closer)}.
_BLOCK_COMMENTS = {
    "<!--": ("<!--", "-->"), "{{--": ("{{--", "--}}"), "{{!--": ("{{!--", "--}}"),
    "{#": ("{#", "#}"), "<%#": ("<%#", "%>"), "@*": ("@*", "*@"),
}


def _find_block_header(source: str, block: tuple[str, str]) -> tuple[int, int] | None:
    """Return the character range of the first template comment that holds CodeDNA fields."""
    start = source.find(block[0])
    while start != -1:
        end = source.find(block[1], start + len(block[0]))
        if end == -1:
            return None
        if re.search(r"^[\s#*-]*(?:exports|rules):", source[start:end], re.MULTILINE):
            return start, end
        start = source.find(block[0], end)
    return None


def parse_block_header(source: str, block: tuple[str, str]) -> dict[str, str] | None:
    """Parse a header written inside one template comment such as <!-- --> or {{-- --}}.

    Rules:   Field text keeps its continuation lines; decoration (--, #, *) is stripped.
    """
    span = _find_block_header(source, block)
    if span is None:
        return None
    lines = source[span[0] + len(block[0]):span[1]].splitlines()
    fields = {"first_line": lines[0].strip()}
    current = ""
    for line in lines[1:]:
        text = re.sub(r"^\s*(?:--|[#*])?\s*", "", line).rstrip()
        match = re.match(r"(exports|used_by|related|wiki|rules|agent|message):", text)
        if match and not is_field_text(match.group(1), current, fields):
            current = match.group(1)
            # Rules: repeated agent:/message: lines are history — accumulate, never overwrite.
            fields[current] = f"{fields[current]}\n{text}" if current in fields else text
        elif current and text:
            fields[current] += "\n" + text
        elif current in ("exports", "used_by"):
            current = ""
    return fields


def rewrite_structural_fields(text: str, exports: str, used_by: str, marks: tuple[str, ...] = ()) -> str:
    """Replace the exports: and used_by: values inside header text, adding the fields if missing.

    Rules:   The only header writer behind `codedna refresh`, for docstrings, comments and templates.
             Every other line MUST stay byte-identical and in place: rebuilding a header from parsed
             fields lost repeated rules: lines and reordered agent:/message: history.
             A blank header line ends exports:/used_by:, as in the parsers: what follows is prose.
             marks: comment decorations allowed before a field name, longest first.
             ↳ tests/test_refresh_in_place.py::test_repeated_fields_survive_in_order
    """
    values = {"exports": exports, "used_by": used_by}
    mark = f"(?:{'|'.join(map(re.escape, marks))})?" if marks else ""
    field_re = re.compile(rf"(\s*{mark}\s*)(exports|used_by|related|wiki|rules|agent|message):")
    blank_re = re.compile(rf"\s*{mark}\s*")

    def render(name: str, lead: str) -> list[str]:
        first, *rest = values[name].split("\n")
        indent = lead.replace("/**", " *").replace("/*", " *")
        return [f"{lead}{name}: {first}", *(f"{indent}         {line.strip()}" for line in rest)]

    result: list[str] = []
    seen: set[str] = set()
    active = ""  # field the current line belongs to
    current = ""  # last field seen, also after a blank line
    first_field: tuple[int, str] | None = None
    exports_span: tuple[int, int] | None = None
    for line in text.split("\n"):
        closes = bool(marks) and line.rstrip().endswith("*/")
        match = field_re.match(line)
        if match and not is_field_text(match.group(2), current, seen):
            lead, active = match.groups()
            current = active
            if first_field is None:
                first_field = len(result), lead
            if active in values:
                if active not in seen:
                    start = len(result)
                    result.extend(render(active, lead))
                    if active == "exports":
                        exports_span = start, len(result)
                seen.add(active)
                if closes:
                    result[-1] += " */"
                continue
        elif blank_re.fullmatch(line):
            active = ""
        elif active in values:
            if not closes:
                continue
            active = ""
            if line.strip() != "*/":
                result[-1] += " */"
                continue
        result.append(line)

    missing = [name for name in values if name not in seen]
    if not missing:
        return "\n".join(result)
    if first_field is None:
        added = [line for name in missing for line in render(name, "")]
        return "\n".join([text.rstrip(), "", *added, ""])
    index, lead = first_field
    if missing == ["used_by"] and exports_span and not result[exports_span[1] - 1].endswith("*/"):
        index = exports_span[1]
    elif "/*" in lead:
        # Rules: a field on the opening line moves below it, so the new lines stay inside the comment.
        opener = lead.rstrip()
        result[index:index + 1] = [opener, re.sub(r"/\*\*?", " *", lead) + result[index][len(lead):]]
        index += 1
    indent = re.sub(r"/\*\*?", " *", lead)
    result[index:index] = [line for name in missing for line in render(name, indent)]
    return "\n".join(result)


def refresh_block_header(source: str, block: tuple[str, str], exports: str, used_by: str) -> str | None:
    """Replace only exports: and used_by: inside a template comment header.

    Rules:   Every other header line and all template markup stay byte-identical.
    """
    span = _find_block_header(source, block)
    if span is None:
        return None
    header = rewrite_structural_fields(source[span[0]:span[1]], exports, used_by, ("--", "#", "*"))
    return source[:span[0]] + header + source[span[1]:]


def refresh_comment_header(source: str, fields: dict[str, str], comment_prefix: str,
                           exports: str, used_by: str) -> str:
    """Replace only exports: and used_by: in the comment header that parse_codedna_comment_header found.

    Rules:   fields MUST come from the same source: its _header_start/_header_end locate the block.
             The comment style is kept: a /** */ header stays a /** */ header.
    """
    lines = source.splitlines(keepends=True)
    start, end = int(fields["_header_start"]), int(fields["_header_end"]) + 1
    marks = ("/**", "/*", "//", "#", "*", comment_prefix)
    header = rewrite_structural_fields("".join(lines[start:end]), exports, used_by, marks)
    return "".join(lines[:start]) + header + "".join(lines[end:])


@dataclass
class LangFuncInfo:
    """Info about a public function/method in a non-Python source file (for L2 Rules:)."""
    name: str
    start_line: int        # 1-based line of the function/method keyword
    has_doc: bool          # True if a doc block (PHPDoc, JSDoc, etc.) already exists above
    has_rules: bool        # True if a Rules: annotation already exists
    source_snippet: str    # ≤20 lines of method body for LLM context
    language: str          # e.g. "php", "typescript", "go"


@dataclass
class LangFileInfo:
    """Extracted information from a non-Python source file."""
    path: Path
    rel: str
    exports: list[str] = field(default_factory=list)
    deps: list[str] = field(default_factory=list)        # imported module paths (best-effort)
    funcs: list["LangFuncInfo"] = field(default_factory=list)  # public funcs for L2 (GATE 3)
    has_codedna: bool = False
    parseable: bool = True
    default_export: str = ""  # name of the default export, "default" when it has none


class LanguageAdapter(ABC):
    """Base class for CodeDNA language adapters.

    Rules:   extract_info() is best-effort — partial results are acceptable.
             inject_header() must preserve the original file if it already has CodeDNA annotations.
    """

    @property
    @abstractmethod
    def comment_prefix(self) -> str:
        """Single-line comment prefix for this language (e.g. '//' or '#').

        Rules:   Concrete adapters must return syntax valid for their language.
        """

    @abstractmethod
    def extract_info(self, path: Path, repo_root: Path) -> LangFileInfo:
        """Parse a source file and return structural information.

        Rules:   Implementations never raise; failures return parseable=False.
        """

    @abstractmethod
    def inject_header(self, source: str, rel: str, exports: str, used_by: str,
                      rules: str, model_id: str, today: str) -> str:
        """Prepend or replace a CodeDNA comment block.

        Rules:   Implementations must preserve valid syntax and be idempotent.
        """

    def inject_function_rules(self, source: str, func: "LangFuncInfo", rules_text: str) -> str:
        """Inject a Rules: annotation above a public function/method.

        Rules:   Default implementation returns source unchanged — only adapters
                 that support L2 (e.g. PHP via PHPDoc) override this method.
                 Must be idempotent: if func.has_rules is True, return source unchanged.
        """
        return source

    def has_codedna_header(self, source: str) -> bool:
        """Quick check: does source already contain a CodeDNA block in any comment format?

        Rules:   Must detect headers in // comments, # comments, /** */ blocks,
                 and {# #} / {{-- --}} template blocks. Prevents duplicate headers
                 when re-running codedna init on already-annotated files.
                 Detects both full headers (exports:/used_by:) and reduced headers (rules:/agent:).
                 Scan the FULL source — a 16KB truncation missed headers after large HTML
                 prefixes in mixed PHP templates (issue #4), causing duplicate injection.
        """
        return parse_codedna_comment_header(source, self.comment_prefix) is not None

    def parse_codedna_fields(self, source: str) -> dict[str, str] | None:
        """Parse native structured CodeDNA fields when comments are not the carrier.

        Rules:   Return None for ordinary comment-based languages so callers use the
                 canonical comment parser. Native-frame adapters must return raw field
                 values keyed by exports, used_by, related, rules, agent, and message.
                 Template languages (prefix listed in _BLOCK_COMMENTS) are handled here.
        """
        block = _BLOCK_COMMENTS.get(self.comment_prefix)
        return parse_block_header(source, block) if block else None

    def refresh_header(self, source: str, exports: str, used_by: str) -> str | None:
        """Refresh native structured exports and used_by fields.

        Rules:   Return None for comment-based languages. Native implementations must
                 preserve semantic and symbol-level annotations byte-for-byte.
        """
        block = _BLOCK_COMMENTS.get(self.comment_prefix)
        return refresh_block_header(source, block, exports, used_by) if block else None

    @staticmethod
    def _detect_provider(model_id: str) -> str:
        """Derive provider string from model_id without importing cli.py (avoids circular import)."""
        m = model_id.lower()
        if m == "codedna-cli (no-llm)":
            return "codedna-cli"
        if m.startswith("deepseek/") or m.startswith("deepseek-"):
            return "deepseek"
        if m.startswith("ollama/") or m.startswith("ollama_chat/"):
            return "ollama"
        if m.startswith("openai/") or m.startswith("gpt"):
            return "openai"
        if m.startswith("gemini/") or m.startswith("google/"):
            return "gemini"
        if m.startswith("anthropic/") or "claude" in m:
            return "anthropic"
        return "unknown"

    def _build_header_lines(self, rel: str, exports: str, used_by: str,
                            rules: str, model_id: str, today: str) -> list[str]:
        """Build a full CodeDNA v0.9 comment block for non-Python languages.

        Rules:   All languages emit the full 4-field header: exports, used_by, rules, agent.
                 exports: and used_by: are written as 'none' when not available — explicit
                 'none' lets the next agent verify the value rather than assume the field is missing.
                 agent: line MUST have exactly 5 pipe-separated fields.
                 provider is derived from model_id — callers must NOT pass it separately.
        """
        p = self.comment_prefix
        filename = Path(rel).name
        stem = Path(rel).stem
        purpose = f"{stem} module"
        provider = self._detect_provider(model_id)

        # Normalize multi-line fields: each continuation line must carry the comment prefix.
        def _normalize_field(value: str, indent: str = "         ") -> str:
            lines = [line.strip() for line in value.splitlines() if line.strip()]
            if len(lines) > 1:
                return f"\n{p}{indent}".join(lines)
            return lines[0] if lines else "none"

        used_by_normalized = _normalize_field(used_by, " " * 9)
        rules_normalized = _normalize_field(rules, " " * 10)

        return [
            f"{p} {filename} — {purpose}.",
            f"{p}",
            f"{p} exports: {exports}",
            f"{p} used_by: {used_by_normalized}",
            f"{p} rules:   {rules_normalized}",
            f"{p} agent:   {model_id} | {provider} | {today} | codedna-cli | initial CodeDNA annotation pass",
            f"{p} message: ",
        ]
