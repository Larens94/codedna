#!/usr/bin/env python3
"""cli.py — CodeDNA v0.9 annotation tool: init, update, check, install.

exports: HAS_LITELLM | HAS_ANTHROPIC | class FuncInfo | class FileInfo | scan_file(path, repo_root) | scan_file_lang(path, repo_root, adapter) | build_used_by(infos) | build_ast_skeleton(source, rel) | class LLM | _EXPORTS_CAP | _USED_BY_CAP | _CODEDNA_FIELD_RE | build_module_docstring(info, ub, rules, model_id) | inject_module_docstring(source, docstring) | inject_function_rules(source, func, rules_text) | _DEFAULT_SKIP_DIRS | collect_files(target, exclude, extensions) | run_lang_files(target, extensions, repo_root, exclude, model, dry_run, force, no_llm, verbose, api_key) | run(target, levels, model, dry_run, exclude, force, no_llm, only_public, verbose, api_key, repo_root, extensions) | cmd_refresh(target, repo_root, exclude, dry_run, verbose) | (+16 more)
used_by: codedna_tool/audit.py → _auto_detect_extensions, _get_extension, _normalize_extensions, _parse_existing_docstring, _parse_lang_header, _read_codedna_excludes, build_used_by, collect_files, scan_file, scan_file_lang
         codedna_tool/context.py → _get_extension, scan_file, scan_file_lang
         codedna_tool/languages/linker.py → _DEFAULT_SKIP_DIRS
         codedna_tool/scan.py → _get_extension
         codedna_tool/wiki.py → _DEFAULT_SKIP_DIRS, _parse_existing_docstring, _parse_lang_header
         tests/test_audit.py → run
         tests/test_cli.py → FileInfo, FuncInfo, LLM, _DEFAULT_SKIP_DIRS, _MANIFEST_SKIP, _TOOL_FILES, _detect_ai_tools, _detect_project_meta, _extract_funcs, _parse_exclude_field, _write_codedna, build_module_docstring, inject_function_rules
         tests/test_context.py → cmd_refresh
         tests/test_issues_4_6_7.py → _TOOL_FILES, _detect_ai_tools
         tests/test_language_adapters.py → collect_files
         tests/test_linker.py → _USED_BY_CAP, _fmt_used_by, run_lang_files
         tests/test_refresh.py → _parse_existing_docstring, _parse_lang_header, _rebuild_docstring, _rebuild_lang_header, _replace_lang_header
wiki:    docs/wiki/cli.md
rules:   L2 uses Python AST for .py and adapter-provided function metadata for supported source languages.
LLM calls are capped at 2 per Python file; --no-llm skips all LLM calls.
_resolve_dep must NOT filter by top_pkg — filesystem existence is the guard.
scan_file handles 3 import patterns: (1) from .mod import X, (2) from . import X
(submodule-first then __init__.py symbol), (3) from pkg import X (tries pkg/X.py
before falling back to pkg/__init__.py). All 3 were previously under-resolved.
_parse_existing_docstring must accumulate repeated message: fields — they are append-only.
_parse_lang_header accepts BOTH single-line (// #) AND docblock (/** * */) headers.
LiteLLM and provider SDKs must be imported only when LLM() is instantiated.
NEVER print `pip install codedna`: that PyPI name belongs to an unrelated project — use the git URL.
Installed hooks must degrade to a no-op when the codedna CLI is not on PATH — never block an edit.
agent:   claude-fable-5-2 | anthropic | 2026-12-18 | s_20261218_scope | wire verify --changed/--base/--review-rules; summary counts errors and warnings separately
claude-fable-5-2 | anthropic | 2026-12-22 | s_20261222_context | add `context` command and make the installed Claude PreToolUse hook call `codedna context --hook`
claude-opus-5-6 | anthropic | 2026-12-22 | s_20261222_firstrun | installed pre-commit hook no longer suggests the unrelated PyPI package
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_scan | add scan command; init on one file or subdirectory builds used_by from the whole project
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_langs | byte-safe _write_source, used_by capped at 20, source-root suffix resolution shared in build_used_by
AST for structure (exports, used_by, candidates). Python only.
LLM only for semantic content (rules:, function Rules:).
Language adapters for non-Python files (TypeScript, Go, …) via languages/ package.
Commands:
install        Setup CodeDNA in a project (pre-commit hook + AI tool prompt + .codedna)
init   PATH    First-time annotation of every source file under PATH
update PATH    Annotate only files missing CodeDNA headers (incremental)
check  PATH    Report annotation coverage without modifying files
self-update    Upgrade the CodeDNA CLI itself via pip from the GitHub repo
LLM calls: max 2 per Python file (1 module skeleton rules + 1 function batch).
0 calls if file already annotated (skipped by init/update).
Non-Python files: 1 LLM call per file for rules: (or none with --no-llm).
Requires: ANTHROPIC_API_KEY env var (or --api-key) for Anthropic models.
No API key needed for local models via Ollama (pip install 'codedna[litellm] @ git+https://github.com/Larens94/codedna.git').
Provider priority: litellm (all providers) > anthropic (fallback, Claude only).
Multi-language: pass --extensions ts go php rs java kt rb cs swift axl (or with dots).
Supported: .ts .tsx .js .jsx .mjs | .go | .php | .rs | .java | .kt .kts | .rb | .cs | .vb | .swift | .axl
message:
"""

import argparse
import ast
import fnmatch
import importlib
import importlib.util
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Optional

from .languages import SUPPORTED_EXTENSIONS, get_adapter
from .languages.base import parse_codedna_comment_header
from .manifest_store import (
    atomic_write_text,
    append_session,
    mutate_manifest,
    parse_agent_sessions,
    replace_agent_sessions,
    replace_top_level_section,
    prune_sessions,
)

_litellm = None
_anthropic = None
HAS_LITELLM = importlib.util.find_spec("litellm") is not None
HAS_ANTHROPIC = importlib.util.find_spec("anthropic") is not None


# ── Data classes ─────────────────────────────────────────────────────────────


@dataclass
class FuncInfo:
    name: str
    lineno: int  # 1-based, line of "def"
    body_lineno: int  # 1-based, first line of body
    ds_end_lineno: int  # 1-based, last line of docstring (0 = no docstring)
    col_offset: int  # columns of "def" keyword
    has_rules: bool  # already has Rules: annotation
    source: str  # truncated source for LLM prompt
    is_public: bool
    is_dunder: bool
    # Issue #14 (yuzi-co): True when the function body sits on the same line
    # as `def` (e.g. Protocol stubs `async def foo(...) -> T: ...`, or
    # `def foo(): pass`). There is no separate body line to inject a docstring
    # into without rewriting the body — inject_function_rules treats this as
    # a hard skip rather than producing invalid Python.
    is_single_line_stub: bool = False


@dataclass
class FileInfo:
    path: Path
    rel: str
    exports: list[str]
    deps: dict  # {dep_rel_path: [symbols]}
    docstring: Optional[str]
    has_codedna: bool  # already has exports:/used_by:/rules: fields
    funcs: list[FuncInfo]
    parseable: bool
    # Issue #12 (yuzi-co): raw source slice of the docstring contents (between
    # the triple quotes), preserving backslash escapes byte-for-byte.
    # `docstring` above is `ast.get_docstring(tree)` which is the *evaluated*
    # string — Python's parser has already collapsed line continuations and
    # downgraded double backslashes to single. Round-tripping that into a
    # rewritten docstring silently corrupted shell snippets and ASCII
    # diagrams. build_module_docstring prefers this field when present.
    docstring_raw_body: Optional[str] = None


# ── AST analysis ─────────────────────────────────────────────────────────────


def _resolve_dep(module: str, repo_root: Path, top_pkg: str) -> Optional[str]:
    """Resolve a dotted module name to a repo-relative path string.

    Rules:   Do NOT filter by top_pkg — cross-package imports (e.g. analytics → orders)
             must be resolved. Existence check on the filesystem is the correct guard
             against external libraries (os, requests, etc. won't exist under repo_root).
    """
    parts = module.replace(".", "/")
    for suffix in [".py", "/__init__.py"]:
        p = repo_root / f"{parts}{suffix}"
        if p.exists():
            return str(p.relative_to(repo_root))
    return None


def _extract_funcs(tree: ast.AST, source_lines: list[str]) -> list[FuncInfo]:
    funcs = []

    def _walk(node, in_class=False):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                _walk(child, in_class=True)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                # Body start
                # Issue #14 (yuzi-co): when body[0] is itself a decorated
                # function/class, body[0].lineno points to the inner `def`,
                # NOT to the earliest decorator. Injecting at body_lineno-1
                # would land between `@decorator` and `def` — invalid Python.
                # Anchor to the earliest decorator so injection lands BEFORE
                # the whole decorated block.
                if child.body:
                    first = child.body[0]
                    if (isinstance(first, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                            and first.decorator_list):
                        body_ln = min(d.lineno for d in first.decorator_list)
                    else:
                        body_ln = first.lineno
                else:
                    body_ln = child.lineno + 1

                # Issue #14 (yuzi-co): single-line body (`async def foo(): ...`,
                # `def foo(): pass`, `def foo(): return None` — common in
                # Protocol stubs and overload declarations) has no separate
                # line for a docstring. Mark and skip downstream rather than
                # malforming the source.
                is_single_line_stub = bool(child.body) and child.body[0].lineno == child.lineno

                # Docstring span
                ds_end = 0
                has_rules = False
                if child.body:
                    first = child.body[0]
                    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                        ds_val = first.value.value
                        if isinstance(ds_val, str):
                            ds_end = first.end_lineno
                            has_rules = "Rules:" in ds_val

                # Truncated source for LLM
                lines = source_lines[child.lineno - 1 : child.end_lineno]
                src = "\n".join(lines)[:600]

                name = child.name
                funcs.append(
                    FuncInfo(
                        name=name,
                        lineno=child.lineno,
                        body_lineno=body_ln,
                        ds_end_lineno=ds_end,
                        col_offset=child.col_offset,
                        has_rules=has_rules,
                        source=src,
                        is_public=not name.startswith("_"),
                        is_dunder=name.startswith("__") and name.endswith("__"),
                        is_single_line_stub=is_single_line_stub,
                    )
                )

    _walk(tree)
    return funcs


def scan_file(path: Path, repo_root: Path) -> FileInfo:
    """Extract Python exports, internal dependencies, annotations, and functions.

    Rules:   Syntax-invalid or undecodable files return FileInfo(parseable=False);
             dependency resolution must remain repository-local.
    """
    rel = str(path.relative_to(repo_root))
    try:
        source = path.read_text(encoding="utf-8-sig", errors="replace")
        tree = ast.parse(source)
    except (SyntaxError, UnicodeDecodeError):
        return FileInfo(
            path=path, rel=rel, exports=[], deps={}, docstring=None, has_codedna=False, funcs=[], parseable=False
        )

    source_lines = source.splitlines()
    top_pkg = Path(rel).parts[0] if Path(rel).parts else ""

    # Exports: public top-level symbols
    exports = []
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            exports.append(f"class {node.name}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("_"):
                args = [a.arg for a in node.args.args if a.arg not in ("self", "cls")]
                exports.append(f"{node.name}({', '.join(args)})")
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id.isupper():
                    exports.append(t.id)

    # Deps: internal imports only
    deps: dict[str, list[str]] = {}
    file_dir = path.parent
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level > 0:
                # Relative import: from .foo import bar  OR  from . import bar
                # node.module may be None for "from . import X"
                parent = file_dir
                for _ in range(node.level - 1):
                    parent = parent.parent

                if node.module:
                    # from .foo import bar  → resolve .foo to a file
                    rel_target = parent / node.module.replace(".", "/")
                    for suffix in [".py", "/__init__.py"]:
                        candidate = Path(str(rel_target) + suffix)
                        if candidate.exists():
                            try:
                                key = str(candidate.relative_to(repo_root))
                                syms = [a.name for a in node.names if a.name != "*"]
                                deps.setdefault(key, []).extend(syms)
                            except ValueError:
                                # candidate is outside repo_root — skip dep
                                pass
                            break
                else:
                    # from . import X  → X may be a submodule (X.py) or a symbol
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        # Check if X is a submodule file first
                        candidates = [parent / f"{alias.name}.py", parent / alias.name / "__init__.py"]
                        for candidate in candidates:
                            if candidate.exists():
                                try:
                                    key = str(candidate.relative_to(repo_root))
                                    deps.setdefault(key, [])
                                except ValueError:
                                    # candidate is outside repo_root — skip dep
                                    pass
                                break
                        else:
                            # Symbol from the package __init__.py
                            init = parent / "__init__.py"
                            if init.exists():
                                try:
                                    key = str(init.relative_to(repo_root))
                                    deps.setdefault(key, []).append(alias.name)
                                except ValueError:
                                    # init file is outside repo_root — skip dep
                                    pass
            elif node.module:
                # Absolute import: from pkg import X
                # X may be a submodule (pkg/X.py) or a symbol from pkg/__init__.py
                syms = [a.name for a in node.names if a.name != "*"]
                resolved_any = False
                for sym in syms:
                    # Try pkg/X.py or pkg/X/__init__.py first (submodule)
                    sub_key = _resolve_dep(f"{node.module}.{sym}", repo_root, top_pkg)
                    if sub_key:
                        deps.setdefault(sub_key, [])
                        resolved_any = True
                    # Also record dependency on the package itself for re-export tracing
                    pkg_key = _resolve_dep(node.module, repo_root, top_pkg)
                    if pkg_key and not sub_key:
                        deps.setdefault(pkg_key, []).append(sym)
                        resolved_any = True
                # If nothing resolved, try the module itself
                if not resolved_any:
                    key = _resolve_dep(node.module, repo_root, top_pkg)
                    if key:
                        deps.setdefault(key, []).extend(syms)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                key = _resolve_dep(alias.name, repo_root, top_pkg)
                if key:
                    deps.setdefault(key, [])
    for k in deps:
        deps[k] = sorted(set(deps[k]))

    docstring = ast.get_docstring(tree)
    has_codedna = bool(docstring and any(f in docstring for f in ("exports:", "used_by:", "rules:")))
    docstring_raw_body = _extract_module_docstring_raw(source, tree)

    funcs = _extract_funcs(tree, source_lines)

    return FileInfo(
        path=path,
        rel=rel,
        exports=exports,
        deps=deps,
        docstring=docstring,
        has_codedna=has_codedna,
        funcs=funcs,
        parseable=True,
        docstring_raw_body=docstring_raw_body,
    )


def _extract_module_docstring_raw(source: str, tree: ast.Module) -> Optional[str]:
    """Return the raw source slice between the module docstring's triple quotes.

    Rules:   Issue #12 (yuzi-co): ast.get_docstring(tree) returns the *evaluated*
             docstring — Python's parser has already collapsed line continuations
             and downgraded double-backslash escapes to single. Round-tripping
             that text back into a rewritten docstring silently corrupts shell
             snippets, ASCII diagrams, and any other content with backslash
             escapes. We capture the raw source slice instead so
             build_module_docstring can re-emit it byte-for-byte.
             Returns None when there is no module docstring or when the
             docstring is not a string literal (e.g. f-string — invalid
             docstring but ast still tolerates the Expr node).
             Strips leading newlines so the layout matches ast.get_docstring's
             "first line is the summary" convention used by _extract_docstring_body.
    """
    if not (tree.body and isinstance(tree.body[0], ast.Expr)):
        return None
    val = tree.body[0].value
    if not isinstance(val, ast.Constant) or not isinstance(val.value, str):
        return None
    seg = ast.get_source_segment(source, val)
    if seg is None:
        return None
    for q in ('"""', "'''"):
        if seg.startswith(q) and seg.endswith(q) and len(seg) >= 6:
            seg = seg[3:-3]
            break
    return seg.lstrip("\n")


def scan_file_lang(path: Path, repo_root: Path, adapter) -> FileInfo:
    """Scan a non-Python file via a language adapter and wrap result in FileInfo.

    Rules:   adapter.extract_info() returns LangFileInfo where deps is list[str]
             (list of dep file paths). We convert to dict[str, list[str]] so
             build_used_by() can process Python + non-Python uniformly.
             funcs=[] — L2 extraction per non-Python is not yet implemented (GATE 3).
             docstring=None — non-Python files don't have a single "docstring" node;
             has_codedna is detected by adapter.has_codedna_header() instead.
    """
    lang_info = adapter.extract_info(path, repo_root)
    # Rules: adapters return raw import strings; this is the single place they become file paths,
    # so every command (init, refresh, verify, impact, context, scan) sees the same graph.
    from codedna_tool.languages.linker import link_deps
    deps_dict = {dep: [] for dep in link_deps(path, repo_root, lang_info.deps)}
    return FileInfo(
        path=lang_info.path,
        rel=lang_info.rel,
        exports=lang_info.exports,
        deps=deps_dict,
        docstring=None,
        has_codedna=lang_info.has_codedna,
        funcs=[],
        parseable=lang_info.parseable,
    )


def build_used_by(infos: dict[str, FileInfo]) -> dict[str, dict[str, list[str]]]:
    """Invert deps graph → {file: {importer: [symbols]}}.

    Rules:   Preserve imported symbol lists; callers format empty lists as file-only dependencies.
             Packages and templates may use their own source root (`from models import`,
             `@include('partials.row')`): resolve such keys only when exactly one file ends
             with that path. This MUST stay here, shared by init, refresh and verify — when only
             verify did it, it reported drift that refresh could not fix.
             ↳ tests/test_linker.py::test_init_and_verify_agree_on_source_root_imports
    """
    used_by: dict[str, dict] = {}
    for rel, info in infos.items():
        for dep, syms in info.deps.items():
            used_by.setdefault(dep, {})[rel] = syms
    by_name: dict[str, list[str]] = {}
    for rel in infos:
        by_name.setdefault(rel.rsplit("/", 1)[-1], []).append(rel)
    for dependency in [dep for dep in used_by if dep not in infos]:
        matches = [rel for rel in by_name.get(dependency.rsplit("/", 1)[-1], [])
                   if rel.endswith("/" + dependency)]
        if len(matches) == 1:
            for caller, symbols in used_by.pop(dependency).items():
                if caller != matches[0]:
                    used_by.setdefault(matches[0], {}).setdefault(caller, symbols)
    return used_by


# ── AST skeleton builder ─────────────────────────────────────────────────────


def build_ast_skeleton(source: str, rel: str) -> str:
    """
    Build a compact structural summary of a Python file for LLM consumption.

    Includes every class, every method signature, and the first meaningful
    body line of each method — so the LLM sees the full file architecture
    regardless of file length, at a fraction of the token cost.

    Rules:   On invalid Python return at most the first 3000 source characters.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source[:3000]

    lines = source.splitlines()
    parts = [f"# {rel}  ({len(source)} bytes, {len(lines)} lines)\n"]

    def _first_body_line(node) -> str:
        """Return first non-docstring body line, stripped, max 80 chars."""
        for stmt in node.body:
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
                continue  # skip docstring
            ln = stmt.lineno - 1
            text = lines[ln].strip()[:80] if ln < len(lines) else ""
            return text
        return ""

    def _fmt_args(node) -> str:
        args = [a.arg for a in node.args.args if a.arg not in ("self", "cls")]
        if node.args.vararg:
            args.append(f"*{node.args.vararg.arg}")
        if node.args.kwarg:
            args.append(f"**{node.args.kwarg.arg}")
        return ", ".join(args)

    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(b) for b in node.bases) if node.bases else ""
            header = f"class {node.name}({bases}):" if bases else f"class {node.name}:"
            cls_doc = ast.get_docstring(node)
            if cls_doc:
                header += f"  # {cls_doc.split(chr(10))[0].strip()[:70]}"
            parts.append(header)

            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    sig = f"    def {child.name}({_fmt_args(child)})"
                    preview = _first_body_line(child)
                    if preview:
                        sig += f"  →  {preview}"
                    parts.append(sig)
            parts.append("")

        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            sig = f"def {node.name}({_fmt_args(node)})"
            preview = _first_body_line(node)
            if preview:
                sig += f"  →  {preview}"
            parts.append(sig)

    return "\n".join(parts)


# ── LLM calls ────────────────────────────────────────────────────────────────


class LLM:
    """Unified LLM client.

    Provider resolution order:
    1. litellm  — supports any model string: ollama/llama3, gpt-4o-mini,
                  gemini/gemini-2.0-flash, claude-haiku-4-5-20251001, etc.
    2. anthropic — fallback if litellm is not installed and model is a Claude model.

    Install options:
      pip install 'codedna[litellm] @ git+https://github.com/Larens94/codedna.git'    # all providers + local models via Ollama
      pip install 'codedna[anthropic] @ git+https://github.com/Larens94/codedna.git'  # Anthropic only (legacy)
      pip install 'codedna[all] @ git+https://github.com/Larens94/codedna.git'        # both
    """

    def __init__(self, model: str, api_key: Optional[str] = None):
        global _litellm, _anthropic
        self.model = model
        self._use_litellm = HAS_LITELLM
        self._client = None

        if HAS_LITELLM:
            # Rules: import LiteLLM only when an LLM client is actually requested;
            # read-only and --no-llm commands must never initialize its network cost map.
            if _litellm is None:
                _litellm = importlib.import_module("litellm")
            # litellm reads API keys from env vars automatically.
            # If the caller passes --api-key, inject it into the right env var.
            if api_key:
                provider = self._detect_provider(model)
                env_map = {
                    "anthropic": "ANTHROPIC_API_KEY",
                    "openai": "OPENAI_API_KEY",
                    "gemini": "GEMINI_API_KEY",
                    "deepseek": "DEEPSEEK_API_KEY",
                    "mistral": "MISTRAL_API_KEY",
                    "cohere": "COHERE_API_KEY",
                }
                env_key = env_map.get(provider)
                if env_key:
                    os.environ[env_key] = api_key
        elif HAS_ANTHROPIC:
            if _anthropic is None:
                _anthropic = importlib.import_module("anthropic")
            # Legacy fallback — only works for Claude models.
            self._client = _anthropic.Anthropic(api_key=api_key or os.environ.get("ANTHROPIC_API_KEY"))
        else:
            raise ImportError(
                "No LLM backend found.\n"
                "  All providers (including local Ollama): pip install 'codedna[litellm] @ git+https://github.com/Larens94/codedna.git'\n"
                "  Anthropic only:                        pip install 'codedna[anthropic] @ git+https://github.com/Larens94/codedna.git'\n"
                "  Skip AI entirely:                      codedna init ./ --no-llm"
            )

    @staticmethod
    def _detect_provider(model: str) -> str:
        """Detect provider from model string prefix or well-known name."""
        m = model.lower()
        if m.startswith("ollama/") or m.startswith("ollama_chat/"):
            return "ollama"
        if m.startswith("openai/") or m.startswith("gpt"):
            return "openai"
        if m.startswith("gemini/") or m.startswith("google/"):
            return "gemini"
        if m.startswith("deepseek/") or m.startswith("deepseek-"):
            return "deepseek"
        if m.startswith("mistral/"):
            return "mistral"
        if m.startswith("cohere/"):
            return "cohere"
        if m.startswith("anthropic/") or "claude" in m:
            return "anthropic"
        return "unknown"

    def _call(self, prompt: str, max_tokens: int = 200) -> str:
        # Rules: 90s request timeout — DeepSeek occasionally holds open TCP sockets
        # without sending response; without a timeout the whole init pipeline hangs.
        if self._use_litellm:
            r = _litellm.completion(
                model=self.model,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=max_tokens,
                timeout=90,
            )
            return r.choices[0].message.content.strip()
        # Anthropic fallback
        r = self._client.with_options(timeout=90.0).messages.create(
            model=self.model, max_tokens=max_tokens, messages=[{"role": "user", "content": prompt}]
        )
        return r.content[0].text.strip()

    def module_rules(self, rel: str, source: str) -> str:
        """Generate rules content for a Python module in one call.

        Rules:   Build the compact AST skeleton before prompting; never send the full file blindly.
        """
        skeleton = build_ast_skeleton(source, rel)
        return self._module_rules_from_context(rel, f"```\n{skeleton}\n```")

    def module_rules_raw(self, rel: str, source_snippet: str) -> str:
        """1 call → rules: content for a non-Python module (uses raw source snippet).

        Rules:   Use this for PHP/Go/TS/Ruby/etc — build_ast_skeleton() is Python-only.
                 source_snippet should be the first 2000 chars of the file.
        """
        return self._module_rules_from_context(rel, f"```\n{source_snippet}\n```")

    def _module_rules_from_context(self, rel: str, context_block: str) -> str:
        """Shared prompt builder for module_rules and module_rules_raw."""
        resp = self._call(
            "You are generating the `rules:` field for a CodeDNA v0.9 module header.\n\n"
            "Below is the source context of the file.\n\n"
            f"File: {rel}\n{context_block}\n\n"
            "Write 1-3 lines of hard architectural constraints a future agent MUST know before editing.\n"
            "Focus on constraints that apply to the whole module, not individual functions.\n"
            "Do NOT hint at specific bugs. Return only the constraint text.\n"
            "If no meaningful constraints exist, return exactly: none",
            max_tokens=150,
        )
        if not resp or not resp.strip():
            print(f"    WARNING: LLM returned empty rules for {rel} — using 'none'")
            return "none"
        return resp

    def package_purpose(self, pkg_name: str, key_files: list[str], exports_sample: str) -> str:
        """Generate a package purpose description in one call.

        Rules:   Return no trailing period and fall back deterministically when the response is empty.
        """
        resp = self._call(
            "You are writing the `purpose:` field for a CodeDNA `.codedna` manifest entry.\n\n"
            f"Package: {pkg_name}/\n"
            f"Key files: {', '.join(key_files)}\n"
            f"Exports sample: {exports_sample[:400]}\n\n"
            "Write ONE sentence (≤15 words) describing what this package does.\n"
            "Be specific and concrete. Focus on domain responsibility, not implementation.\n"
            "Return only the sentence, no quotes, no punctuation at end.",
            max_tokens=60,
        )
        return resp.strip().rstrip(".") if resp else f"{pkg_name} package"

    # Rules: never send more than _L2_BATCH_SIZE functions per call —
    #        large files (e.g. 38-fn app.py) overflow max_tokens and produce truncated JSON.
    _L2_BATCH_SIZE = 12

    def function_rules_batch(self, rel: str, funcs: list[FuncInfo]) -> dict[str, str]:
        """N calls per file (batched) → {func_name: 'constraint' or 'SKIP'}.

        Rules:   Batches of _L2_BATCH_SIZE to keep prompt + response within token limits.
                 max_tokens scales with batch size (50 tokens per function).
                 _parse_json_response() attempts partial extraction before giving up.
        """
        if not funcs:
            return {}
        result: dict[str, str] = {}
        for i in range(0, len(funcs), self._L2_BATCH_SIZE):
            batch = funcs[i : i + self._L2_BATCH_SIZE]
            result.update(self._function_rules_single_batch(rel, batch))
        return result

    def _function_rules_single_batch(self, rel: str, funcs: list[FuncInfo]) -> dict[str, str]:
        """1 LLM call for a batch of ≤ _L2_BATCH_SIZE functions."""
        blocks = "\n\n".join(f"### {f.name}\n```python\n{f.source}\n```" for f in funcs)
        # Scale max_tokens with batch size — 50 tokens per function is a safe upper bound
        max_tok = max(400, len(funcs) * 50)
        resp = self._call(
            f"File: {rel}\n\n"
            "For each function, does it have NON-OBVIOUS domain constraints a future developer MUST know?\n"
            "YES → brief constraint (1-2 lines). NO → SKIP.\n\n"
            f"{blocks}\n\n"
            f'Return ONLY valid JSON: {{"func_name": "constraint or SKIP", ...}}',
            max_tokens=max_tok,
        )
        parsed = self._parse_json_response(resp)
        if parsed is None:
            print(f"    WARNING: LLM returned invalid JSON for function rules in {rel} — skipping batch")
            return {}
        return parsed

    def lang_function_rules_batch(self, rel: str, funcs: list, lang: str) -> dict[str, str]:
        """LLM batch for non-Python functions using LangFuncInfo.source_snippet.

        Rules:   Same batching + JSON contract as function_rules_batch.
                 lang param sets the code fence language (e.g. 'php', 'typescript', 'go').
                 funcs items must have .name, .source_snippet, .has_rules attributes.
                 Skips funcs where has_rules=True (already annotated).
        """
        candidates = [f for f in funcs if not f.has_rules]
        if not candidates:
            return {}
        result: dict[str, str] = {}
        for i in range(0, len(candidates), self._L2_BATCH_SIZE):
            batch = candidates[i : i + self._L2_BATCH_SIZE]
            blocks = "\n\n".join(
                f"### {f.name}\n```{lang}\n{f.source_snippet}\n```" for f in batch
            )
            max_tok = max(400, len(batch) * 50)
            resp = self._call(
                f"File: {rel}\n\n"
                "For each function, does it have NON-OBVIOUS domain constraints a future developer MUST know?\n"
                "YES → brief constraint (1-2 lines). NO → SKIP.\n\n"
                f"{blocks}\n\n"
                f'Return ONLY valid JSON: {{"func_name": "constraint or SKIP", ...}}',
                max_tokens=max_tok,
            )
            parsed = self._parse_json_response(resp)
            if parsed is None:
                print(f"    WARNING: LLM returned invalid JSON for function rules in {rel} — skipping batch")
            else:
                result.update(parsed)
        return result

    @staticmethod
    def _parse_json_response(resp: str) -> Optional[dict]:
        """Extract a JSON object from an LLM response, tolerating markdown fences,
        leading/trailing prose, reasoning tags, and truncation.

        Rules:   Tries four strategies in order — first dict wins:
                 1. Strip ```json fences (any position) and parse what's inside.
                 2. Direct parse of the trimmed input.
                 3. Locate the first balanced `{...}` block via `raw_decode` —
                    handles "Here is the JSON: {...}", "<think>…</think>\\n{...}",
                    trailing commentary, and any wrapper text.
                 4. Truncated JSON — find last complete "key":"value" pair and
                    close the object (max_tokens cut mid-response).
                 Returns None when no strategy yields a dict. Caller emits a
                 WARNING and skips the batch. When the env var
                 CODEDNA_DEBUG_LLM_RESPONSES is set to a directory path, the
                 raw response is appended to a file there for offline diagnosis
                 — reporters of "invalid JSON" issues can opt-in without code
                 changes.
        """
        if not resp:
            return None
        clean = resp.strip()

        # Strategy 1: ```json ... ``` (anywhere in the response)
        if "```" in clean:
            parts = clean.split("```")
            for i, section in enumerate(parts):
                if i % 2 == 0:
                    continue  # outside fence
                candidate = section
                if candidate.startswith("json"):
                    candidate = candidate[4:]
                candidate = candidate.strip()
                try:
                    return json.loads(candidate)
                except (json.JSONDecodeError, ValueError):
                    continue

        # Strategy 2: direct parse
        try:
            return json.loads(clean)
        except (json.JSONDecodeError, ValueError):
            pass

        # Strategy 3: locate the first balanced {...} block.
        # raw_decode returns the first complete JSON object and the index where
        # parsing stopped — so trailing prose is naturally ignored. To cope with
        # leading prose, scan every '{' until one parses cleanly.
        decoder = json.JSONDecoder()
        idx = clean.find("{")
        while idx >= 0:
            try:
                obj, _ = decoder.raw_decode(clean[idx:])
                if isinstance(obj, dict):
                    return obj
            except (json.JSONDecodeError, ValueError):
                pass
            idx = clean.find("{", idx + 1)

        # Strategy 4: truncated JSON — find last complete "key":"value" entry
        # before the cut point and close the object.
        try:
            last_comma = clean.rfind('",')
            if last_comma > 0:
                candidate = clean[: last_comma + 1].rstrip().rstrip(",") + "\n}"
                brace = candidate.find("{")
                if brace >= 0:
                    return json.loads(candidate[brace:])
        except (json.JSONDecodeError, ValueError):
            pass

        # All strategies exhausted. Optionally persist the raw response so the
        # next reporter of an "invalid JSON" issue gives us a reproducible
        # sample without needing a code patch.
        debug_dir = os.environ.get("CODEDNA_DEBUG_LLM_RESPONSES")
        if debug_dir:
            try:
                from pathlib import Path as _P
                from datetime import datetime as _dt
                p = _P(debug_dir)
                p.mkdir(parents=True, exist_ok=True)
                stamp = _dt.utcnow().strftime("%Y%m%dT%H%M%S_%fZ")
                (p / f"llm_unparseable_{stamp}.txt").write_text(
                    resp, encoding="utf-8"
                )
            except OSError:
                # Logging is best-effort — never let it mask the real failure.
                pass
        return None


# ── Docstring builders ────────────────────────────────────────────────────────


_EXPORTS_CAP = 20  # max entries before truncation — prevents unreadable walls of text in large files

def _fmt_exports(exports: list[str]) -> str:
    if not exports:
        return "none"
    if len(exports) <= _EXPORTS_CAP:
        return " | ".join(exports)
    return " | ".join(exports[:_EXPORTS_CAP]) + f" | (+{len(exports) - _EXPORTS_CAP} more)"


_USED_BY_CAP = 20  # max callers listed in a header — every reader pays for these lines


def _fmt_used_by(ub: dict[str, list[str]]) -> str:
    """Render callers for a header, capped at _USED_BY_CAP.

    Rules:   Keep the "(+N more" marker: verify reads it as "capped on purpose", not as drift.
             Production callers come before tests, they are the ones a change can break.
    """
    from codedna_tool.scan import is_test_path

    if not ub:
        return "none"
    callers = sorted(ub)
    if len(callers) > _USED_BY_CAP:
        callers = sorted(callers, key=lambda caller: (is_test_path(caller), caller))[:_USED_BY_CAP]
    lines = []
    for importer in callers:
        syms = ub[importer]
        lines.append(f"{importer} → {', '.join(syms)}" if syms else importer)
    if len(ub) > len(callers):
        lines.append(f"(+{len(ub) - len(callers)} more, full list: codedna impact <this file>)")
    return lines[0] if len(lines) == 1 else "\n         ".join(lines)


def _write_source(path: Path, content: str) -> None:
    """Write an annotated source file, keeping its byte order mark and line endings.

    Rules:   Annotating MUST change only the header. Sources are read BOM-free with universal
             newlines, so both are restored here from the original bytes; a file that is not
             valid UTF-8 is left untouched because decoding it already lost characters.
             ↳ tests/test_linker.py::test_annotating_keeps_bom_and_crlf
             ↳ tests/test_linker.py::test_non_utf8_source_is_never_rewritten
    """
    raw = path.read_bytes()
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        print(f"  SKIP  {path} (not UTF-8, left unchanged)", file=sys.stderr)
        return
    if b"\r\n" in raw and raw.count(b"\r\n") * 2 > raw.count(b"\n"):
        content = content.replace("\r\n", "\n").replace("\n", "\r\n")
    if raw.startswith(b"\xef\xbb\xbf"):
        content = "\ufeff" + content
    atomic_write_text(path, content)


def _purpose(rel: str, existing: Optional[str]) -> str:
    if existing:
        first = existing.strip().split("\n")[0].strip()
        while " — " in first:
            after = first.split(" — ", 1)[1].strip()
            if after and not after.startswith(("exports:", "used_by:", "rules:")):
                first = after
            else:
                break
        first = first.rstrip(".")
        if first and not first.startswith(("exports:", "used_by:", "rules:")) and len(first) <= 80:
            return first
    stem = Path(rel).stem
    parent = Path(rel).parent.name
    return f"Package init for {parent}" if stem == "__init__" else f"{stem} module"


# Field markers that must be filtered from a preserved docstring body so that
# `init --force` over an already-annotated file doesn't emit duplicate fields.
_CODEDNA_FIELD_RE = re.compile(
    r"^\s*(exports|used_by|related|wiki|rules|agent|message)\s*:",
    re.IGNORECASE,
)


def _extract_docstring_body(existing: Optional[str]) -> str:
    """Return the prose body of an existing module docstring (everything after
    the summary line), stripping CodeDNA field lines and their continuations.

    Rules:   Single-line docstrings have no body — return ''.
             CodeDNA field lines (exports:/used_by:/related:/wiki:/rules:/agent:/message:)
             AND their indented continuation lines are dropped, otherwise an
             `init --force` over an annotated file would emit duplicate fields.
             All other content (prose, ASCII tables, indented code examples,
             section underlines) is preserved verbatim — it is the user's
             documentation and must NOT be reformatted.
             Strips leading/trailing blank lines so the caller controls the layout.
    """
    if not existing:
        return ""
    lines = existing.split("\n")
    if len(lines) <= 1:
        return ""

    body_lines = lines[1:]
    filtered: list[str] = []
    skipping_field = False
    for line in body_lines:
        if _CODEDNA_FIELD_RE.match(line):
            skipping_field = True
            continue
        if skipping_field:
            # Continuation = non-empty indented line right after a field line.
            if line.startswith((" ", "\t")) and line.strip():
                continue
            skipping_field = False
        filtered.append(line)

    while filtered and not filtered[0].strip():
        filtered.pop(0)
    while filtered and not filtered[-1].strip():
        filtered.pop()

    return "\n".join(filtered)


def build_module_docstring(info: FileInfo, ub: dict, rules: str, model_id: str) -> str:
    """Build a canonical Python CodeDNA module docstring.

    Rules:   Preserve existing prose and raw backslash escapes; field order is
             exports, used_by, rules, agent, message.
    """
    today = date.today().isoformat()
    provider = (
        "codedna-cli"
        if model_id == "codedna-cli (no-llm)"
        else LLM._detect_provider(model_id)
    )
    # Issue #10: preserve any existing prose body BELOW the summary line so we
    # don't silently destroy hand-authored module documentation (multi-paragraph
    # descriptions, examples, notes, ASCII diagrams). CodeDNA fields already in
    # the original body get stripped to avoid duplication on `init --force`.
    # Issue #12: prefer the raw source slice (docstring_raw_body) over the
    # evaluated docstring — ast.get_docstring collapses line continuations and
    # downgrades double-backslash escapes to single, both of which silently
    # corrupt shell snippets and ASCII art on rewrite. The raw slice preserves
    # backslash escapes byte-for-byte.
    body_source = info.docstring_raw_body if info.docstring_raw_body is not None else info.docstring
    str_preserved_body = _extract_docstring_body(body_source)

    lines = [
        f'"""{info.rel} — {_purpose(info.rel, info.docstring)}.',
        "",
    ]
    if str_preserved_body:
        lines.append(str_preserved_body)
        lines.append("")
    lines.extend([
        f"exports: {_fmt_exports(info.exports)}",
        f"used_by: {_fmt_used_by(ub)}",
        f"rules:   {rules}",
        f"agent:   {model_id} | {provider} | {today} | codedna-cli | initial CodeDNA annotation pass",
        "message: ",
        '"""',
    ])
    return "\n".join(lines) + "\n"


# ── Source injection ──────────────────────────────────────────────────────────


def inject_module_docstring(source: str, docstring: str) -> str:
    """Replace or prepend module docstring.

    Rules:   Normalize \r\n and bare \r to \n before splitting — .split('\n') on
             CRLF input leaves \r at line endings which corrupts the written file.
    """
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    lines = source.split("\n")
    start = 0
    if lines and lines[0].startswith("#!"):
        start = 1
    if start < len(lines) and lines[start].startswith("# -*-"):
        start += 1
    while start < len(lines) and not lines[start].strip():
        start += 1

    end = None
    if start < len(lines):
        stripped = lines[start].strip()
        if stripped.startswith(('"""', "'''")):
            q = stripped[:3]
            if stripped.count(q) >= 2 and len(stripped) > 6:
                end = start
            else:
                for i in range(start + 1, len(lines)):
                    if q in lines[i]:
                        end = i
                        break

    before = "\n".join(lines[:start])
    after = "\n".join(lines[end + 1 :] if end is not None else lines[start:])
    parts = [p for p in [before, docstring.rstrip(), after] if p]
    return "\n".join(parts)


def inject_function_rules(source: str, func: FuncInfo, rules_text: str) -> str:
    """Inject Rules: into a function docstring (or create one).

    Rules:   Caller must apply from BOTTOM to TOP to preserve line numbers.
             Issue #14 (yuzi-co): a single-line body (Protocol stub
             `async def foo(): ...`, `def foo(): pass`, etc.) has no
             separate line for a docstring; rewriting it would change the
             body semantics. Skip injection and return source unchanged
             rather than emitting invalid Python.
    """
    if func.is_single_line_stub:
        return source

    lines = source.split("\n")
    indent = " " * (func.col_offset + 4)

    if func.ds_end_lineno > 0:
        # Has existing docstring
        body_ln = func.body_lineno  # 1-based
        ds_end = func.ds_end_lineno  # 1-based

        if body_ln == ds_end:
            # Single-line docstring → expand
            idx = body_ln - 1  # 0-based
            raw = lines[idx].strip()
            q = '"""' if raw.startswith('"""') else "'''"
            inner = raw[3:-3].strip()
            new = [
                f"{indent}{q}{inner}",
                "",
                f"{indent}Rules:   {rules_text}",
                f"{indent}{q}",
            ]
            lines = lines[:idx] + new + lines[idx + 1 :]
        else:
            # Multi-line: insert before closing quotes
            end_idx = ds_end - 1  # 0-based
            lines = lines[:end_idx] + ["", f"{indent}Rules:   {rules_text}"] + lines[end_idx:]
    else:
        # No docstring → insert one before first body statement
        idx = func.body_lineno - 1  # 0-based
        new = [
            f'{indent}"""',
            f"{indent}Rules:   {rules_text}",
            f'{indent}"""',
        ]
        lines = lines[:idx] + new + lines[idx:]

    return "\n".join(lines)


# ── Pipeline ──────────────────────────────────────────────────────────────────


def _get_extension(path: Path) -> str:
    """Return the file extension, handling compound extensions like .blade.php.

    Rules:   Compound extensions (.blade.php, etc.) take priority over simple suffix.
             Falls back to path.suffix for standard extensions.
    """
    name = path.name.lower()
    # Check for known compound extensions
    _COMPOUND_EXTS = [".blade.php"]
    for ext in _COMPOUND_EXTS:
        if name.endswith(ext):
            return ext
    return path.suffix.lower()


def _expand_exclude(patterns: list[str]) -> list[str]:
    """Expand exclude globs so leading '**/<dir>/**' also matches root-level <dir>.

    Rules:   fnmatch (and pathlib.match pre-3.13) does NOT treat `**` as a
             multi-segment glob — it collapses to single `*`, which requires at
             least one parent segment. Issue #11 (yuzi-co): `**/infrastructure/**`
             therefore never matched root-level `infrastructure/`. Conservative
             expansion: when a pattern starts with `**/`, also include the form
             without that prefix so it matches when <dir> sits at the repo root.
             Patterns are kept as-is — never removed — so this is purely additive.
    """
    out: list[str] = []
    for p in patterns:
        out.append(p)
        if p.startswith("**/"):
            stripped = p[3:]
            if stripped and stripped not in out:
                out.append(stripped)
    return out


# Canonical "always skip" directory set — the foundation every codedna scan
# (init, manifest, wiki) must honour. Pre-fix this set was duplicated inline
# in 3 places (collect_files local var, _MANIFEST_SKIP, wiki.SKIP_DIRS) and
# silently drifted: a real-world session ate ~25 min and ~$0.30 of LLM calls
# annotating files inside `.claude/worktrees/<wt-id>/` because `init`'s skip
# set didn't include `.claude` or `worktrees` (only wiki.py did).
# The drift guard test test_collect_files_skip_set_matches_wiki_skip_dirs
# enforces this baseline against wiki.SKIP_DIRS and _MANIFEST_SKIP.
_DEFAULT_SKIP_DIRS = frozenset({
    "__pycache__", ".git", ".hg", ".svn",
    "venv", ".venv", "env", ".env",
    "node_modules", "vendor", "bower_components",
    "dist", "build",
    ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    "migrations", "__pypackages__",
    "_repo_cache",
    # AI agent worktrees / IDE state — added after the Silicore-style
    # session above. Without these, `init` happily annotates ephemeral
    # `.claude/worktrees/<wt-id>/` trees.
    ".claude", "worktrees",
    # Issue #13 (yuzi-co): Go's analysistest fixtures live under testdata/
    # and encode expected diagnostic positions as `// want "…"` comments
    # tied to specific line numbers. Inserting an 8-line CodeDNA header
    # at the top of those files shifts every line down and breaks the
    # analyzer's tests. `go test` itself ignores testdata/ for build
    # purposes — we follow the same convention.
    "testdata",
    # Laravel scaffolding/runtime dirs (reported by Vibe Bridge on a
    # Laravel 12 project): bootstrap/ holds framework bootstrap + cache,
    # storage/ holds runtime logs/cache/sessions — never project source.
    # Counting them tanked coverage (280 files incl. framework internals).
    "bootstrap", "storage",
})


def collect_files(target: Path, exclude: list[str], extensions: Optional[list[str]] = None) -> list[Path]:
    """Collect source files under target matching the given extensions.

    Rules:   Default extensions = ['.py'] (Python only).
             extensions values must include leading dot (e.g. ['.ts', '.go']).
             Supports compound extensions (e.g. '.blade.php').
             Exclude globs are expanded so leading '**/<dir>/**' also matches
             root-level <dir> (issue #11).
             Skip set is the canonical _DEFAULT_SKIP_DIRS — keeping this
             inline (drifting from wiki/manifest) silently annotates
             .claude/worktrees and other AI-agent ephemera.
    """
    if extensions is None:
        extensions = [".py"]
    if target.is_file():
        return [target] if _get_extension(target) in extensions else []
    skip = _DEFAULT_SKIP_DIRS
    expanded_exclude = _expand_exclude(exclude)
    files = []
    for f in sorted(target.rglob("*")):
        if not f.is_file():
            continue
        if any(p in f.parts for p in skip):
            continue
        if _get_extension(f) not in extensions:
            continue
        # Skip Go test files (*_test.go) — test infrastructure, not project source
        if f.suffix == ".go" and f.stem.endswith("_test"):
            continue
        rel_str = str(f.relative_to(target))
        if any(fnmatch.fnmatch(rel_str, p) or f.match(p) for p in expanded_exclude):
            continue
        files.append(f)
    return files


def _normalize_extensions(raw: Optional[list[str]]) -> list[str]:
    """Normalize extension list: ensure leading dot, lowercase."""
    if not raw:
        return [".py"]
    return [e if e.startswith(".") else f".{e}" for e in raw]


def _auto_detect_extensions(target: Path) -> list[str]:
    """Scan target directory and return extensions that have matching language adapters.

    Rules:   Always includes .py. Only returns extensions for which an adapter exists.
             Skips __pycache__, .git, venv, node_modules, etc.
    """
    skip = {"__pycache__", ".git", "venv", ".venv", "node_modules",
            "migrations", "dist", "build", ".tox", ".mypy_cache"}
    set_str_found_exts: set[str] = {".py"}

    if not target.is_dir():
        ext = _get_extension(target)
        if get_adapter(ext):
            set_str_found_exts.add(ext)
        return sorted(set_str_found_exts)

    for f in target.rglob("*"):
        if not f.is_file():
            continue
        if any(p in f.parts for p in skip):
            continue
        ext = _get_extension(f)
        if ext not in set_str_found_exts and get_adapter(ext):
            set_str_found_exts.add(ext)

    return sorted(set_str_found_exts)


def run_lang_files(
    target: Path,
    extensions: list[str],
    repo_root: Path,
    exclude: list[str],
    model: str,
    dry_run: bool,
    force: bool,
    no_llm: bool,
    verbose: bool,
    api_key: Optional[str],
) -> tuple[int, int]:
    """Annotate non-Python source files using language adapters (L1 + L2 where supported).

    Rules:   Returns (annotated_count, llm_call_count) — caller adds llm_call_count to its own counter.
             Only runs for extensions that have a registered adapter.
             L2 (function Rules:) runs for adapters that override inject_function_rules() (e.g. PHP).
             L2 requires LLM — skipped when no_llm=True.
    """
    lang_exts = [e for e in extensions if e != ".py" and get_adapter(e) is not None]
    if not lang_exts:
        return 0, 0

    lang_files = collect_files(target, exclude, extensions=lang_exts)
    if not lang_files:
        return 0, 0

    print(f"\nMulti-language pass ({', '.join(lang_exts)})  {len(lang_files)} files")

    llm: Optional[LLM] = None
    if not no_llm:
        try:
            llm = LLM(model=model, api_key=api_key)
        except Exception as e:
            print(f"  Warning: LLM unavailable ({e}). rules: will be 'none'")

    today = date.today().isoformat()
    annotated = 0
    llm_calls = 0

    from codedna_tool.languages.linker import reset_index
    reset_index()
    # Build cross-file used_by graph for all non-Python files before annotating.
    lang_infos: dict[str, FileInfo] = {}
    for path in lang_files:
        adapter = get_adapter(_get_extension(path))
        if adapter is not None:
            lang_infos[str(path.relative_to(repo_root))] = scan_file_lang(path, repo_root, adapter)
    if target.is_file() or target != repo_root:
        # Callers outside the target count too; they are scanned, never annotated.
        list_str_graph_exts = [e for e in _auto_detect_extensions(repo_root) if e != ".py"]
        for path in collect_files(repo_root, exclude, extensions=list_str_graph_exts):
            rel = str(path.relative_to(repo_root))
            adapter = get_adapter(_get_extension(path))
            if rel not in lang_infos and adapter is not None:
                lang_infos[rel] = scan_file_lang(path, repo_root, adapter)
    ub_graph_lang = build_used_by(lang_infos)

    for path in lang_files:
        adapter = get_adapter(_get_extension(path))
        if adapter is None:
            continue

        info = adapter.extract_info(path, repo_root)
        if not info.parseable:
            if verbose:
                print(f"  SKIP (unreadable)  {info.rel}")
            continue

        if info.has_codedna and not force:
            if verbose:
                print(f"  skip (annotated)   {info.rel}")
            continue

        source = path.read_text(encoding="utf-8-sig", errors="replace")
        exports_str = _fmt_exports(info.exports)
        used_by_str = _fmt_used_by(ub_graph_lang.get(info.rel, {}))

        rules_str = "none"
        if llm and info.exports:
            try:
                snippet = source[:2000]
                # Rules: use module_rules_raw for non-Python — module_rules() uses Python AST skeleton
                rules_str = llm.module_rules_raw(info.rel, snippet)
                llm_calls += 1
            except Exception:
                rules_str = "none"

        agent_id = "codedna-cli (no-llm)" if no_llm else model
        new_source = adapter.inject_header(
            source, info.rel, exports_str, used_by_str, rules_str, agent_id, today
        )

        if new_source != source:
            if not dry_run:
                _write_source(path, new_source)
            annotated += 1
            if verbose:
                print(f"  L1  {info.rel}  exports: {exports_str[:60]}")

        # L2 pass: inject function Rules: for adapters that support it (e.g. PHP)
        # Re-read info to get funcs (extract_info was already called above)
        if llm and info.funcs:
            lang = info.funcs[0].language if info.funcs else "unknown"
            try:
                rules_map = llm.lang_function_rules_batch(info.rel, info.funcs, lang)
                llm_calls += 1
            except Exception as e:
                print(f"    L2 skipped ({type(e).__name__}): {str(e)[:80]}")
                rules_map = {}

            if rules_map:
                # Apply bottom-to-top to preserve line numbers
                current_source = path.read_text(encoding="utf-8-sig", errors="replace")
                sorted_funcs = sorted(info.funcs, key=lambda f: f.start_line, reverse=True)
                for func in sorted_funcs:
                    r = rules_map.get(func.name, "SKIP")
                    if r and r != "SKIP":
                        current_source = adapter.inject_function_rules(current_source, func, r)
                if not dry_run:
                    _write_source(path, current_source)
                if verbose:
                    n_injected = sum(1 for f in info.funcs if rules_map.get(f.name, "SKIP") != "SKIP")
                    print(f"  L2  {info.rel}  {n_injected} Rules: injected")

    print(f"  Annotated {annotated} non-Python files")
    return annotated, llm_calls


def run(
    target: Path,
    levels: list[int],
    model: str,
    dry_run: bool,
    exclude: list[str],
    force: bool,
    no_llm: bool,
    only_public: bool,
    verbose: bool,
    api_key: Optional[str],
    repo_root: Optional[Path] = None,
    extensions: Optional[list[str]] = None,
):
    """Run the complete annotation pipeline for Python and selected adapters.

    Rules:   Use at most two LLM calls per Python file and zero when --no-llm;
             all writes must use atomic_write_text.
    """
    effective_root = target if target.is_dir() else target.parent
    if repo_root is None:
        repo_root = effective_root
    all_exts = _normalize_extensions(extensions)
    py_files = collect_files(target, exclude, extensions=[".py"])

    print("CodeDNA Annotator v0.9")
    print(f"Target      {target}")
    print(f"Extensions  {', '.join(all_exts)}")
    print(f"Levels      {levels}")
    print(f"Mode        {'DRY RUN' if dry_run else 'WRITE'}")
    print(f"LLM         {'disabled (--no-llm)' if no_llm else model}")
    print(f"Python      {len(py_files)} files")
    print()

    # Pass 1 — scan target files (these are the ones we will annotate)
    print("Pass 1/3  Scanning...", flush=True)
    infos: dict[str, FileInfo] = {}
    for f in py_files:
        info = scan_file(f, repo_root)
        if info.parseable:
            infos[info.rel] = info
    print(f"          {len(infos)} parsed  ({len(py_files) - len(infos)} skipped)")

    # Pass 2 — used_by graph
    # If repo_root differs from the effective target root, scan the full repo so
    # we can find callers that live outside the target subdirectory.
    print("Pass 2/3  Building dependency graph...", flush=True)
    graph_infos: dict[str, FileInfo] = dict(infos)
    if repo_root != effective_root or target.is_file():
        repo_files = collect_files(repo_root, exclude)
        target_paths = {info.path for info in infos.values()}
        for f in repo_files:
            if f not in target_paths:
                extra = scan_file(f, repo_root)
                if extra.parseable:
                    graph_infos[extra.rel] = extra
        print(
            f"          graph built from {len(graph_infos)} files "
            f"({len(infos)} target + {len(graph_infos) - len(infos)} repo)"
        )
    ub_graph = build_used_by(graph_infos)
    edges = sum(len(v) for v in ub_graph.values())
    print(f"          {edges} edges across {len(ub_graph)} files")

    # Pass 3 — annotate
    print("Pass 3/3  Annotating...", flush=True)

    llm: Optional[LLM] = None
    if not no_llm:
        if not HAS_LITELLM and not HAS_ANTHROPIC:
            print("  Warning: no LLM backend found.")
            print("           Run: pip install 'codedna[litellm] @ git+https://github.com/Larens94/codedna.git'  (all providers)")
            print("           Falling back to --no-llm (rules: none)")
        else:
            try:
                llm = LLM(model=model, api_key=api_key)
            except Exception as e:
                print(f"  Warning: LLM unavailable ({e}). rules: will be 'none'")

    l1_count = l2_count = llm_calls = 0

    for rel, info in sorted(infos.items()):
        source = info.path.read_text(encoding="utf-8-sig", errors="replace")
        modified = source
        file_changed = False

        if verbose:
            print(f"\n  {rel}")

        # ── Level 2: function Rules: (applied FIRST against original source) ──
        # CRITICAL: L2 uses AST line numbers from the original scan. L1 adds
        # lines at the top of the file, shifting all subsequent positions.
        # By applying L2 first (bottom-to-top on original source), then L1
        # (which only touches the module docstring at the very top), we ensure
        # L2 injections always land at the correct positions.
        if 2 in levels:
            candidates = [
                f
                for f in info.funcs
                if not f.has_rules
                and not f.is_dunder
                and (not only_public or f.is_public)
                and len(f.source.strip()) > 60  # skip trivial one-liners
            ]

            if candidates:
                rules_map: dict[str, str] = {}
                if llm:
                    # Rules: LLM failure (timeout, rate-limit) on ONE file must not
                    # abort the whole init run — skip L2 for this file and continue.
                    # Always print the error (not only verbose) so silent rate-limits
                    # are visible in logs.
                    try:
                        rules_map = llm.function_rules_batch(rel, candidates)
                        llm_calls += 1
                    except Exception as e:
                        print(f"  ⚠️  L2 skipped {rel} ({type(e).__name__}): {str(e)[:120]}")

                # Apply bottom-to-top to keep earlier line numbers valid
                to_inject = [
                    (f, rules_map.get(f.name, "SKIP"))
                    for f in candidates
                    if rules_map.get(f.name, "SKIP") not in ("SKIP", "", None)
                ]
                for func, rules_text in sorted(to_inject, key=lambda x: x[0].lineno, reverse=True):
                    modified = inject_function_rules(modified, func, rules_text)
                    l2_count += 1
                    file_changed = True
                    if verbose:
                        print(f"    L2  {func.name}(): {rules_text[:60]}")

        # ── Level 1: module docstring (applied AFTER L2) ───────────────────
        # L1 replaces/prepends the module docstring at the top of the file.
        # Since L2 has already been applied, any line-number shifts from L1
        # don't affect L2 (which is already done).
        if 1 in levels:
            if info.has_codedna and not force:
                if verbose:
                    print("    L1  skip (already annotated)")
            else:
                rules = "none"
                if llm:
                    try:
                        rules = llm.module_rules(rel, source)
                        llm_calls += 1
                    except Exception as e:
                        print(f"  ⚠️  L1 llm skipped {rel} ({type(e).__name__}): {str(e)[:120]}")

                ub = ub_graph.get(rel, {})
                agent_id = "codedna-cli (no-llm)" if no_llm else model
                docstring = build_module_docstring(info, ub, rules, agent_id)
                modified = inject_module_docstring(modified, docstring)
                l1_count += 1
                file_changed = True

                if verbose:
                    print(f"    L1  rules: {rules[:70]}")

        # Write
        if file_changed and modified != source:
            if not dry_run:
                _write_source(info.path, modified)

    # Non-Python languages
    if any(e != ".py" for e in all_exts):
        _, lang_llm_calls = run_lang_files(
            target=target,
            extensions=all_exts,
            repo_root=repo_root,
            exclude=exclude,
            model=model,
            dry_run=dry_run,
            force=force,
            no_llm=no_llm,
            verbose=verbose,
            api_key=api_key,
        )
        llm_calls += lang_llm_calls

    # Summary
    print()
    print("=" * 50)
    if 1 in levels:
        verb = "Would annotate" if dry_run else "Annotated"
        print(f"L1 modules   {verb} {l1_count} files")
    if 2 in levels:
        verb = "Would add" if dry_run else "Added"
        print(f"L2 functions {verb} Rules: to {l2_count} functions")
    print(f"LLM calls    {llm_calls}")
    if dry_run:
        print()
        print("Dry run — no files written.")


# ── Refresh command ───────────────────────────────────────────────────────────


def _parse_existing_docstring(docstring: str) -> dict[str, str]:
    """Parse a CodeDNA docstring into field dict, preserving raw values.

    Rules:   Must preserve multi-line field values (rules: with continuations).
             Returns dict with keys: first_line, body, exports, used_by, rules, agent (+ any message: lines).
             body = prose between the summary line and the first CodeDNA field
             (Issue #10 — hand-authored module documentation). Kept verbatim
             (indentation, blank lines) minus leading/trailing blank lines so
             _rebuild_docstring can round-trip it; refresh used to drop it.
    """
    fields: dict[str, str] = {}
    current_field = None
    current_lines: list[str] = []
    body_lines: list[str] = []

    def flush() -> None:
        # Rules: message: is append-only and may repeat — a later block must extend the
        # earlier one, never overwrite it (refresh used to keep only the last message).
        value = "\n".join(current_lines)
        previous = fields.get(current_field)
        fields[current_field] = f"{previous}\n{value}" if previous else value

    for i, line in enumerate(docstring.splitlines()):
        stripped = line.strip()
        if i == 0:
            fields["first_line"] = stripped
            continue

        # Check if line starts a new field
        for field_name in ("exports:", "used_by:", "related:", "wiki:", "rules:", "agent:", "message:"):
            if stripped.startswith(field_name):
                if current_field:
                    flush()
                current_field = field_name.rstrip(":")
                current_lines = [stripped]
                break
        else:
            if current_field is None:
                body_lines.append(line.rstrip())
            # Continuation line (indented) or blank
            elif stripped:
                current_lines.append(stripped)

    if current_field:
        flush()

    while body_lines and not body_lines[0].strip():
        body_lines.pop(0)
    while body_lines and not body_lines[-1].strip():
        body_lines.pop()
    if body_lines:
        fields["body"] = "\n".join(body_lines)

    return fields


def _rebuild_docstring(fields: dict[str, str], new_exports: str, new_used_by: str) -> str:
    """Rebuild a CodeDNA docstring with updated exports/used_by, preserving related/wiki/rules/agent/message.

    Rules:   Must preserve the exact related:, wiki:, rules: and agent: (including message: sub-fields).
             Only exports: and used_by: are replaced.
             wiki: is an optional pointer to a deeper markdown doc.
    """
    first_line = fields.get("first_line", "module — unknown.")
    related = fields.get("related", "")
    wiki = fields.get("wiki", "")
    rules = fields.get("rules", "rules:   none")
    agent = fields.get("agent", "agent:   unknown")
    message = fields.get("message", "message: ")

    lines = [f'"""{first_line}', ""]
    body = fields.get("body", "")
    if body:
        lines.extend([body, ""])
    lines.extend([
        f"exports: {new_exports}",
        f"used_by: {new_used_by}",
    ])
    if related:
        lines.append(related)
    if wiki:
        lines.append(wiki)
    lines.extend([rules, agent, message, '"""'])
    return "\n".join(lines) + "\n"


def _parse_lang_header(source: str, comment_prefix: str) -> dict[str, str] | None:
    """Parse a non-Python CodeDNA comment header into field dict.

    Rules:   Returns None if no CodeDNA header found.
             Parses // exports:, // used_by:, // rules:, // agent:, // message: lines.
             Also parses JSDoc/PHPDoc-style docblock headers (/** ... */ where each
             line starts with '*') — some agents/tools emit headers in this format
             even though inject_header writes single-line // comments. Without this,
             refresh and wiki bootstrap silently skipped every docblock-annotated file.
             Preserves multi-line continuation values (indented lines after a field).
    """
    return parse_codedna_comment_header(source, comment_prefix)


def _rebuild_lang_header(fields: dict[str, str], new_exports: str, new_used_by: str,
                         comment_prefix: str) -> str:
    """Rebuild a non-Python CodeDNA comment header with updated exports/used_by.

    Rules:   Preserves related:, wiki:, rules:, agent:, message: exactly as-is.
             Only exports: and used_by: are replaced.
             Multi-line used_by entries are indented with the comment prefix.
             wiki: is an optional one-line pointer to a deeper markdown doc.
    """
    p = comment_prefix
    first_line = fields.get("first_line", "module.")
    related = fields.get("related", "")
    wiki = fields.get("wiki", "")
    rules = fields.get("rules", "rules:   none")
    agent = fields.get("agent", "agent:   unknown")
    message = fields.get("message", "")

    lines = [f"{p} {first_line}", f"{p}"]

    lines.append(f"{p} exports: {new_exports}")

    # Multi-line used_by
    ub_lines = new_used_by.split("\n")
    lines.append(f"{p} used_by: {ub_lines[0]}")
    for ub in ub_lines[1:]:
        lines.append(f"{p}          {ub}")

    # Preserve related: if present
    if related:
        related_content = related.replace("related:", "").strip() if related.startswith("related:") else related
        r_lines = related_content.split("\n")
        lines.append(f"{p} related: {r_lines[0]}")
        for r in r_lines[1:]:
            lines.append(f"{p}          {r}")

    # Preserve wiki: if present (pointer to deeper markdown doc)
    if wiki:
        wiki_content = wiki.replace("wiki:", "").strip() if wiki.startswith("wiki:") else wiki
        lines.append(f"{p} wiki:    {wiki_content}")

    # Multi-line rules
    rules_content = rules.replace("rules:", "").strip() if rules.startswith("rules:") else rules
    r_lines = rules_content.split("\n")
    lines.append(f"{p} rules:   {r_lines[0]}")
    for r in r_lines[1:]:
        lines.append(f"{p}          {r}")

    # Multi-line agent
    agent_content = agent.replace("agent:", "").strip() if agent.startswith("agent:") else agent
    a_lines = agent_content.split("\n")
    lines.append(f"{p} agent:   {a_lines[0]}")
    for a in a_lines[1:]:
        lines.append(f"{p} {a}")

    if message:
        msg_content = message.replace("message:", "").strip() if message.startswith("message:") else message
        lines.append(f"{p} message: {msg_content}")

    return "\n".join(lines)


def _replace_lang_header(source: str, fields: dict[str, str], new_header: str) -> str:
    """Replace the CodeDNA comment header block in a non-Python source file.

    Rules:   Uses _header_start and _header_end from fields to locate the block.
             Preserves everything before and after the header block.
    """
    src_lines = source.splitlines(keepends=True)
    start = int(fields.get("_header_start", "0"))
    end = int(fields.get("_header_end", "0"))

    before = "".join(src_lines[:start])
    after = "".join(src_lines[end + 1:])

    return before + new_header + "\n" + after


def cmd_refresh(target: Path, repo_root: Optional[Path], exclude: list[str],
                dry_run: bool, verbose: bool):
    """Refresh exports: and used_by: via AST/tree-sitter. Zero LLM cost.

    Rules:   Only updates files that already have CodeDNA headers.
             Only changes exports: and used_by: — preserves related:, rules:, agent:, message:.
             Scans the ENTIRE project to build the used_by graph, even if target is a single file.
             Scans both Python (via ast) and non-Python (via tree-sitter adapters).
    """
    if repo_root is None:
        repo_root = target if target.is_dir() else target.parent

    from codedna_tool.languages.linker import reset_index
    reset_index()
    # Scan all Python files in project for complete dependency graph
    all_py = collect_files(repo_root, exclude, extensions=[".py"])

    # Auto-detect non-Python extensions with available adapters
    all_exts = _auto_detect_extensions(repo_root)
    non_py_exts = [e for e in all_exts if e != ".py"]
    all_lang = []
    for ext in non_py_exts:
        all_lang.extend(collect_files(repo_root, exclude, extensions=[ext]))

    print("CodeDNA Refresh v0.9")
    print(f"Target      {target}")
    print(f"Mode        {'DRY RUN' if dry_run else 'WRITE'}")
    print(f"Python      {len(all_py)} files scanned for dependency graph")
    if all_lang:
        print(f"Non-Python  {len(all_lang)} files ({', '.join(non_py_exts)})")
    print()

    # Pass 1: scan all Python files
    infos: dict[str, FileInfo] = {}
    for f in all_py:
        info = scan_file(f, repo_root)
        if info.parseable:
            infos[info.rel] = info

    # Pass 1b: scan non-Python files via language adapters
    lang_infos: dict[str, FileInfo] = {}
    for f in all_lang:
        ext = _get_extension(f)
        adapter = get_adapter(ext)
        if adapter is None:
            continue
        info = scan_file_lang(f, repo_root, adapter)
        if info.parseable:
            infos[info.rel] = info
            lang_infos[info.rel] = info

    # Pass 2: build used_by graph from ALL files (Python + non-Python)
    ub_graph = build_used_by(infos)

    # Pass 3: determine which files to refresh
    if target.is_file():
        rel_target = str(target.relative_to(repo_root))
        targets = {rel_target: infos.get(rel_target)}
    else:
        targets = infos

    updated = 0
    skipped = 0

    for rel, info in targets.items():
        if info is None or not info.has_codedna:
            skipped += 1
            if verbose:
                print(f"  skip (no header)   {rel}")
            continue

        new_exports = _fmt_exports(info.exports)
        new_used_by = _fmt_used_by(ub_graph.get(rel, {}))

        # Non-Python files: use lang header parser
        if rel in lang_infos:
            ext = _get_extension(info.path)
            adapter = get_adapter(ext)
            if adapter is None:
                skipped += 1
                continue
            source = info.path.read_text(encoding="utf-8-sig", errors="replace")
            fields = adapter.parse_codedna_fields(source)
            native_header = fields is not None
            if fields is None:
                fields = _parse_lang_header(source, adapter.comment_prefix)
            if fields is None:
                skipped += 1
                continue

            old_exp = fields.get("exports", "")
            old_ub = fields.get("used_by", "")
            old_exp_val = old_exp.replace("exports:", "").strip() if old_exp else ""
            old_ub_val = old_ub.replace("used_by:", "").strip() if old_ub else ""

            # Rules: never degrade a real annotation to "none" — if the parser
            # finds nothing, trust the existing LLM-annotated value.
            if new_exports == "none" and old_exp_val and old_exp_val != "none":
                new_exports = old_exp_val
            if new_used_by == "none" and old_ub_val and old_ub_val != "none":
                new_used_by = old_ub_val

            if old_exp_val == new_exports and old_ub_val == new_used_by:
                if verbose:
                    print(f"  unchanged          {rel}")
                continue

            if native_header:
                new_source = adapter.refresh_header(source, new_exports, new_used_by)
                if new_source is None:
                    skipped += 1
                    continue
            else:
                new_header = _rebuild_lang_header(fields, new_exports, new_used_by,
                                                  adapter.comment_prefix)
                new_source = _replace_lang_header(source, fields, new_header)

            if not dry_run:
                _write_source(info.path, new_source)

            updated += 1
            changes = []
            if old_exp_val != new_exports:
                changes.append("exports")
            if old_ub_val != new_used_by:
                changes.append("used_by")
            print(f"  {'DRY ' if dry_run else ''}updated  {rel}  ({', '.join(changes)})")
            continue

        # Python files: use docstring parser
        if not info.docstring:
            skipped += 1
            continue

        # Issue #12: prefer the raw slice so backslash escapes round-trip.
        old_fields = _parse_existing_docstring(
            info.docstring_raw_body if info.docstring_raw_body is not None else info.docstring
        )

        # Check if anything changed
        old_exports_raw = old_fields.get("exports", "")
        old_used_by_raw = old_fields.get("used_by", "")

        # Normalize for comparison
        old_exp_val = old_exports_raw.replace("exports:", "").strip() if old_exports_raw else ""
        old_ub_val = old_used_by_raw.replace("used_by:", "").strip() if old_used_by_raw else ""

        # Rules: never degrade a real annotation to "none" — if the parser
        # finds nothing, trust the existing LLM-annotated value.
        if new_exports == "none" and old_exp_val and old_exp_val != "none":
            new_exports = old_exp_val
        if new_used_by == "none" and old_ub_val and old_ub_val != "none":
            new_used_by = old_ub_val

        if old_exp_val == new_exports and old_ub_val == new_used_by:
            if verbose:
                print(f"  unchanged          {rel}")
            continue

        # Rebuild docstring
        new_docstring = _rebuild_docstring(old_fields, new_exports, new_used_by)

        # Replace in source
        source = info.path.read_text(encoding="utf-8-sig", errors="replace")
        new_source = inject_module_docstring(source, new_docstring)

        if not dry_run:
            _write_source(info.path, new_source)

        updated += 1
        if verbose or True:  # always show updates
            changes = []
            if old_exp_val != new_exports:
                changes.append("exports")
            if old_ub_val != new_used_by:
                changes.append("used_by")
            print(f"  {'DRY ' if dry_run else ''}updated  {rel}  ({', '.join(changes)})")

    print()
    print(f"Refreshed {updated} files ({skipped} skipped, {len(targets)} total)")
    return 0


# ── Check command ─────────────────────────────────────────────────────────────


def cmd_check(target: Path, repo_root: Optional[Path], exclude: list[str], verbose: bool,
              extensions: Optional[list[str]] = None):
    """Report annotation coverage without modifying any files.

    Rules:   Return non-zero when any parseable source lacks required L1 or L2 annotations.
    """
    effective_root = target if target.is_dir() else target.parent
    if repo_root is None:
        repo_root = effective_root
    all_exts = _normalize_extensions(extensions)

    py_files = collect_files(target, exclude, extensions=[".py"])
    lang_files = [f for e in all_exts if e != ".py" for f in collect_files(target, exclude, extensions=[e])]
    print("CodeDNA Check")
    print(f"Target      {target}")
    print(f"Extensions  {', '.join(all_exts)}")
    print(f"Python      {len(py_files)} files")
    if lang_files:
        print(f"Other       {len(lang_files)} files")
    print()

    total = annotated_l1 = annotated_l2 = unparseable = 0
    missing_l1 = []
    missing_l2 = []

    for f in py_files:
        info = scan_file(f, repo_root)
        total += 1
        if not info.parseable:
            unparseable += 1
            continue

        if info.has_codedna:
            annotated_l1 += 1
        else:
            missing_l1.append(info.rel)

        funcs_need_l2 = [
            fn
            for fn in info.funcs
            if fn.is_public and not fn.is_dunder and not fn.has_rules and len(fn.source.strip()) > 60
        ]
        if not funcs_need_l2:
            annotated_l2 += 1
        else:
            missing_l2.append((info.rel, [fn.name for fn in funcs_need_l2]))

    pct_l1 = 100 * annotated_l1 // total if total else 0
    pct_l2 = 100 * annotated_l2 // total if total else 0

    print(f"L1 (module headers)    {annotated_l1}/{total}  ({pct_l1}%)")
    print(f"L2 (function Rules:)   {annotated_l2}/{total}  ({pct_l2}%)")
    if unparseable:
        print(f"Unparseable            {unparseable}")
    print()

    if verbose and missing_l1:
        print("Missing L1:")
        for rel in missing_l1:
            print(f"  {rel}")
        print()

    if verbose and missing_l2:
        print("Missing L2 Rules::")
        for rel, fns in missing_l2:
            print(f"  {rel}: {', '.join(fns)}")
        print()

    # Non-Python coverage
    lang_missing = []
    for path in lang_files:
        adapter = get_adapter(_get_extension(path))
        if adapter is None:
            continue
        try:
            source = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        rel = str(path.relative_to(effective_root))
        if not adapter.has_codedna_header(source):
            lang_missing.append(rel)

    if lang_files:
        lang_annotated = len(lang_files) - len(lang_missing)
        lang_pct = 100 * lang_annotated // len(lang_files) if lang_files else 100
        print(f"L1 non-Python headers  {lang_annotated}/{len(lang_files)}  ({lang_pct}%)")
        if verbose and lang_missing:
            print("Missing non-Python L1:")
            for r in lang_missing:
                print(f"  {r}")
        print()

    ok = (
        (annotated_l1 == total - unparseable)
        and (annotated_l2 == total - unparseable)
        and not lang_missing
    )
    print("OK — fully annotated" if ok else "INCOMPLETE — run `codedna init` to annotate missing files")
    if lang_missing and not py_files:
        return 0 if not lang_missing else 1
    return 0 if ok else 1


# ── CLI ───────────────────────────────────────────────────────────────────────


def _add_common_args(sub):
    """Shared arguments for init and update."""
    sub.add_argument("path", type=Path, help="File or directory to annotate")
    sub.add_argument(
        "--model",
        default="claude-haiku-4-5-20251001",
        help=(
            "Model to use for generating rules: annotations. "
            "Requires litellm (pip install 'codedna[litellm] @ git+https://github.com/Larens94/codedna.git') for non-Anthropic models. "
            "Examples: "
            "claude-haiku-4-5-20251001 (default, Anthropic), "
            "ollama/llama3 (local, free), "
            "ollama/mistral (local, free), "
            "openai/gpt-4o-mini (OpenAI), "
            "gemini/gemini-2.0-flash (Google). "
            "Use --no-llm to skip AI entirely (rules: none)."
        ),
    )
    sub.add_argument("--dry-run", action="store_true", help="Preview changes without writing files")
    sub.add_argument("--no-llm", action="store_true", help="Structural annotations only — skip LLM (rules: none)")
    sub.add_argument(
        "--all-functions", action="store_true", help="Level 2: include private functions (default: public only)"
    )
    sub.add_argument("--exclude", nargs="*", default=[], help="Glob patterns to exclude")
    sub.add_argument("--api-key", default=None, help="Anthropic API key (default: ANTHROPIC_API_KEY env var)")
    sub.add_argument("--repo-root", type=Path, default=None, help="Project root for used_by graph (default: path)")
    sub.add_argument(
        "--extensions", nargs="*", default=None, metavar="EXT",
        help=(
            f"Extra file extensions to annotate (Python always included). "
            f"Examples: ts go  or  .ts .tsx .go. "
            f"Supported non-Python: {', '.join(SUPPORTED_EXTENSIONS)}"
        ),
    )
    sub.add_argument(
        "--auto", action="store_true",
        help="Auto-detect languages in the project and annotate all supported file types",
    )
    sub.add_argument("-v", "--verbose", action="store_true", help="Per-file progress")


# ── Install command ───────────────────────────────────────────────────────────

# Each value is either a single (remote, local) tuple or a list of such tuples
# for tools that ship multiple files (e.g. Antigravity needs AGENTS.md +
# .agent/workflows/codedna.md). Directory is .agent/ (singular) per Antigravity
# v1.20.3 convention — see https://antigravity.google/docs/rules-workflows.
_TOOL_FILES = {
    "claude":   ("CLAUDE.md",   "CLAUDE.md"),
    "codex":    ("AGENTS.md",   "AGENTS.md"),
    "aider":    ("AGENTS.md",   "AGENTS.md"),
    "cursor":   (".cursorrules", ".cursorrules"),
    "copilot":  ("copilot-instructions.md", ".github/copilot-instructions.md"),
    "cline":    (".clinerules",  ".clinerules"),
    "windsurf": (".windsurfrules", ".windsurfrules"),
    "roo":      (".roorules", ".roorules"),
    "opencode": ("AGENTS.md",   "AGENTS.md"),
    "agents":   [("AGENTS.md", "AGENTS.md"),
                 (".agent/workflows/codedna.md", ".agent/workflows/codedna.md")],
}

# Maps base tool name to its -hooks variant for auto-detect
_TOOL_HOOKS_MAP = {
    "claude": "claude-hooks",
    "cursor": "cursor-hooks",
    "copilot": "copilot-hooks",
    "cline": "cline-hooks",
    "opencode": "opencode-hooks",
}

# Maps -hooks variant back to its base tool (for auto-including the prompt file)
_HOOKS_BASE_MAP = {
    "claude-hooks": "claude",
    "cursor-hooks": "cursor",
    "copilot-hooks": "copilot",
    "cline-hooks": "cline",
    "opencode-hooks": "opencode",
}

_POST_COMMIT_WIKI_HOOK = r'''#!/usr/bin/env bash
# CodeDNA v0.9 post-commit hook — auto-syncs the project wiki.
# Installed by: codedna install --with-wiki-sync
#
# Behaviour: regenerates docs/codedna-wiki.md after every commit.
# The regenerated file lands in your working tree as an unstaged
# change — stage + commit it whenever you want it to travel with
# code (e.g. before pushing).
#
# Non-blocking: any failure (CLI missing, network, etc.) is silenced
# so a wiki regen never breaks `git commit`. Drop the `|| true` if
# you want failures to surface in commit output.

if ! command -v codedna >/dev/null 2>&1; then
    exit 0
fi

REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null)"
if [[ -z "$REPO_ROOT" ]]; then
    exit 0
fi

cd "$REPO_ROOT" && codedna wiki sync . --out docs/codedna-wiki.md >/dev/null 2>&1 || true
exit 0
'''


_PRE_COMMIT_HOOK = r'''#!/usr/bin/env bash
# CodeDNA v0.9 pre-commit hook — validates staged files.
# Installed by: codedna install

set -euo pipefail

CODEDNA=""
for cmd in codedna; do
    if command -v "$cmd" &>/dev/null; then
        CODEDNA="$cmd"
        break
    fi
done

if [[ -z "$CODEDNA" ]]; then
    echo "WARNING: codedna CLI not found in PATH — skipping validation"
    echo "         pipx install git+https://github.com/Larens94/codedna.git"
    exit 0
fi

REPO_ROOT="$(git rev-parse --show-toplevel)"

# Collect staged source files (new, modified, copied)
STAGED=$(git diff --cached --name-only --diff-filter=ACM \
    | grep -E '\.(py|ts|tsx|js|jsx|mjs|go|php|rs|java|kt|kts|rb|cs|swift|axl|blade\.php|j2|jinja2|twig|erb|ejs|hbs|mustache|cshtml|razor|vue|svelte)$' \
    || true)

if [[ -z "$STAGED" ]]; then
    exit 0
fi

echo "CodeDNA v0.9 — validating staged files..."

# Detect extensions in use
EXTS=""
for f in $STAGED; do
    # Handle compound extensions (e.g. .blade.php)
    if [[ "$f" == *.blade.php ]]; then
        EXTS="$EXTS blade.php"
        continue
    fi
    ext="${f##*.}"
    case "$ext" in
        ts|tsx|js|jsx|mjs) EXTS="$EXTS ts" ;;
        go)                EXTS="$EXTS go" ;;
        rs)                EXTS="$EXTS rs" ;;
        java)              EXTS="$EXTS java" ;;
        kt|kts)            EXTS="$EXTS kt" ;;
        rb)                EXTS="$EXTS rb" ;;
        cs)                EXTS="$EXTS cs" ;;
        vb)                EXTS="$EXTS vb" ;;
        swift|axl)         EXTS="$EXTS $ext" ;;
        j2|jinja2)         EXTS="$EXTS j2" ;;
        twig)              EXTS="$EXTS twig" ;;
        erb)               EXTS="$EXTS erb" ;;
        ejs)               EXTS="$EXTS ejs" ;;
        hbs|mustache)      EXTS="$EXTS hbs" ;;
        cshtml|razor)      EXTS="$EXTS cshtml" ;;
        vue)               EXTS="$EXTS vue" ;;
        svelte)            EXTS="$EXTS svelte" ;;
    esac
done
# Deduplicate
EXTS=$(echo "$EXTS" | tr ' ' '\n' | sort -u | tr '\n' ' ')

# Build codedna check args
ARGS=""
if [[ -n "$EXTS" ]]; then
    ARGS="--extensions $EXTS"
fi

# Validate each staged file individually
ERRORS=0
for FILE in $STAGED; do
    FULL="$REPO_ROOT/$FILE"
    [[ -f "$FULL" ]] || continue

    OUTPUT=$("$CODEDNA" check "$FULL" $ARGS 2>&1) || true

    if echo "$OUTPUT" | grep -q "INCOMPLETE"; then
        ERRORS=$((ERRORS + 1))
        echo ""
        echo "FAIL  $FILE"
        echo "      Missing CodeDNA v0.9 header"
    fi
done

echo ""
if [[ $ERRORS -gt 0 ]]; then
    echo "Commit blocked: $ERRORS file(s) missing CodeDNA v0.9 annotations."
    echo ""
    echo "Quick fix:  codedna init <path> --no-llm    (structural only, instant)"
    echo "Full fix:   codedna init <path>              (with AI-generated rules:)"
    echo "Skip once:  git commit --no-verify"
    exit 1
fi

echo "All staged files pass CodeDNA v0.9 validation."
exit 0
'''

_CODEDNA_TEMPLATE = """# .codedna — CodeDNA project manifest
project: {project_name}
description: "{project_name} project"
mode: semi    # human | semi | agent
max_agent_sessions: 5

packages: {{}}

cross_cutting_patterns: {{}}

agent_sessions: []
"""


def _detect_ai_tools(repo_root: Path) -> list[str]:
    """Detect which AI coding tools are likely in use based on existing config files.

    Rules:   Only checks for file existence — never reads file contents.
             When a tool is detected, include its -hooks variant if available.
    """
    list_str_detected_tools = []
    checks = {
        "claude":   [".claude", "CLAUDE.md"],
        "codex":    [".codex", "AGENTS.md"],
        "aider":    [".aider.conf.yml", ".aider.conf.yaml"],
        "cursor":   [".cursor", ".cursorrules"],
        "copilot":  [".github/copilot-instructions.md"],
        "cline":    [".clinerules", ".cline"],
        "windsurf": [".windsurfrules", ".windsurf"],
        "roo":      [".roo", ".roorules"],
        "opencode": [".opencode"],
        # Antigravity uses .agent/ (singular) + GEMINI.md — see
        # https://antigravity.google/docs/rules-workflows
        "agents":   [".agent", "GEMINI.md", ".gemini"],
    }
    for tool, paths in checks.items():
        for p in paths:
            if (repo_root / p).exists():
                list_str_detected_tools.append(tool)
                # Anche la variante hooks se disponibile
                if tool in _TOOL_HOOKS_MAP:
                    list_str_detected_tools.append(_TOOL_HOOKS_MAP[tool])
                break
    return list_str_detected_tools


def _install_claude_hooks(repo_root: Path) -> int:
    """Install hook scripts and settings.local.json for Claude Code.

    Rules:   Do not overwrite settings.local.json if it exists — show merge instructions.
             Scripts go in tools/ with chmod +x.
    """
    import stat
    import urllib.request

    str_tools_raw = "https://raw.githubusercontent.com/Larens94/codedna/main/tools"
    int_count = 0

    # Create tools/ directory
    path_tools = repo_root / "tools"
    path_tools.mkdir(exist_ok=True)

    # Download hook scripts
    hooks = {
        "claude_hook_codedna.sh": "PostToolUse validation script",
        "claude_hook_stop.sh": "Stop session-end protocol",
        "validate_manifests.py": "Manifest validator",
    }

    for filename, desc in hooks.items():
        path_dest = path_tools / filename
        str_url = f"{str_tools_raw}/{filename}"
        try:
            urllib.request.urlretrieve(str_url, str(path_dest))
            if filename.endswith(".sh"):
                path_dest.chmod(path_dest.stat().st_mode | stat.S_IEXEC)
            int_count += 1
        except Exception as e:
            print(f"  FAIL  {filename} — could not fetch: {e}")

    if int_count > 0:
        print(f"  OK    Claude Hooks -> tools/ ({int_count} files)")

    # Crea o avvisa per settings.local.json
    path_settings = repo_root / ".claude" / "settings.local.json"
    if path_settings.exists():
        print("  !!    .claude/settings.local.json already exists — merge hooks manually")
        print("        See: https://github.com/Larens94/codedna#claude-code-hooks")
    else:
        path_settings.parent.mkdir(parents=True, exist_ok=True)
        path_settings.write_text(_CLAUDE_HOOKS_SETTINGS, encoding="utf-8")
        print("  OK    .claude/settings.local.json (hooks configured)")
        int_count += 1

    return int_count


def _install_cursor_hooks(repo_root: Path) -> int:
    """Installa hook scripts per Cursor."""
    import stat
    import urllib.request

    str_raw = "https://raw.githubusercontent.com/Larens94/codedna/main/integrations/cursor-hooks"
    str_tools_raw = "https://raw.githubusercontent.com/Larens94/codedna/main/tools"
    int_count = 0

    path_hooks = repo_root / ".cursor" / "hooks"
    path_hooks.mkdir(parents=True, exist_ok=True)
    path_tools = repo_root / "tools"
    path_tools.mkdir(exist_ok=True)

    files = [
        (f"{str_raw}/after-file-edit.sh", path_hooks / "after-file-edit.sh"),
        (f"{str_raw}/stop.sh", path_hooks / "stop.sh"),
        (f"{str_tools_raw}/validate_manifests.py", path_tools / "validate_manifests.py"),
    ]
    for url, dest in files:
        try:
            urllib.request.urlretrieve(url, str(dest))
            if dest.suffix == ".sh":
                dest.chmod(dest.stat().st_mode | stat.S_IEXEC)
            int_count += 1
        except Exception as e:
            print(f"  FAIL  {dest.name} — could not fetch: {e}")

    if int_count > 0:
        print(f"  OK    Cursor Hooks -> .cursor/hooks/ ({int_count} files)")
    return int_count


def _install_copilot_hooks(repo_root: Path) -> int:
    """Installa hook scripts per GitHub Copilot."""
    import stat
    import urllib.request

    str_raw = "https://raw.githubusercontent.com/Larens94/codedna/main/integrations/copilot-hooks"
    str_tools_raw = "https://raw.githubusercontent.com/Larens94/codedna/main/tools"
    int_count = 0

    path_hooks = repo_root / ".github" / "hooks"
    path_hooks.mkdir(parents=True, exist_ok=True)
    path_tools = repo_root / "tools"
    path_tools.mkdir(parents=True, exist_ok=True)

    files = [
        (f"{str_raw}/hooks.json", path_hooks / "hooks.json"),
        (f"{str_raw}/codedna.sh", path_hooks / "codedna.sh"),
        (f"{str_tools_raw}/validate_manifests.py", path_tools / "validate_manifests.py"),
    ]
    for url, dest in files:
        try:
            urllib.request.urlretrieve(url, str(dest))
            if dest.suffix == ".sh":
                dest.chmod(dest.stat().st_mode | stat.S_IEXEC)
            int_count += 1
        except Exception as e:
            print(f"  FAIL  {dest.name} — could not fetch: {e}")

    if int_count > 0:
        print(f"  OK    Copilot Hooks -> .github/hooks/ ({int_count} files)")
    return int_count


def _install_cline_hooks(repo_root: Path) -> int:
    """Installa hook scripts per Cline."""
    import stat
    import urllib.request

    str_raw = "https://raw.githubusercontent.com/Larens94/codedna/main/integrations/cline-hooks"
    int_count = 0

    # .clinerules may be a flat file (prompt) — hooks require it to be a directory
    path_clinerules = repo_root / ".clinerules"
    if path_clinerules.exists() and path_clinerules.is_file():
        # Move existing prompt file inside the new directory as rules.md
        str_content = path_clinerules.read_text(encoding="utf-8", errors="replace")
        path_clinerules.unlink()
        path_clinerules.mkdir(parents=True, exist_ok=True)
        (path_clinerules / "rules.md").write_text(str_content, encoding="utf-8")
        print("  INFO  .clinerules converted: file -> directory (.clinerules/rules.md)")

    path_hooks = path_clinerules / "hooks"
    path_hooks.mkdir(parents=True, exist_ok=True)

    files = [
        (f"{str_raw}/PostToolUse.sh", path_hooks / "PostToolUse.sh"),
        (f"{str_raw}/TaskStart.sh", path_hooks / "TaskStart.sh"),
    ]
    for url, dest in files:
        try:
            urllib.request.urlretrieve(url, str(dest))
            dest.chmod(dest.stat().st_mode | stat.S_IEXEC)
            int_count += 1
        except Exception as e:
            print(f"  FAIL  {dest.name} — could not fetch: {e}")

    if int_count > 0:
        print(f"  OK    Cline Hooks -> .clinerules/hooks/ ({int_count} files)")
    return int_count


def _install_opencode_hooks(repo_root: Path) -> int:
    """Installa il plugin JS per OpenCode (.opencode/plugins/codedna.js)."""
    import urllib.request

    str_raw = "https://raw.githubusercontent.com/Larens94/codedna/main/integrations/opencode-plugin"
    int_count = 0

    path_plugins = repo_root / ".opencode" / "plugins"
    path_plugins.mkdir(parents=True, exist_ok=True)

    path_dest = path_plugins / "codedna.js"
    str_url = f"{str_raw}/codedna.js"
    try:
        urllib.request.urlretrieve(str_url, str(path_dest))
        int_count += 1
        print("  OK    OpenCode Plugin -> .opencode/plugins/codedna.js")
    except Exception as e:
        print(f"  FAIL  codedna.js — could not fetch: {e}")

    return int_count


# Dispatch per hook installers
_HOOK_INSTALLERS = {
    "claude-hooks": _install_claude_hooks,
    "cursor-hooks": _install_cursor_hooks,
    "copilot-hooks": _install_copilot_hooks,
    "cline-hooks": _install_cline_hooks,
    "opencode-hooks": _install_opencode_hooks,
}


_CLAUDE_HOOKS_SETTINGS = r'''{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [{
          "type": "command",
          "command": "codedna=\".codedna\"; if [[ -f \"$codedna\" ]]; then pkgs=$(grep -c 'purpose:' \"$codedna\" 2>/dev/null || echo 0); proj=$(grep '^project:' \"$codedna\" | head -1 | cut -d' ' -f2-); echo \"{\\\"hookSpecificOutput\\\":{\\\"hookEventName\\\":\\\"SessionStart\\\",\\\"additionalContext\\\":\\\"[CodeDNA] Project: $proj — $pkgs documented modules. Read .codedna and CLAUDE.md before editing source files. Every source edit requires updating agent: with today's date.\\\"}}\"; fi",
          "timeout": 5
        }]
      }
    ],
    "PreToolUse": [
      {
        "matcher": "Write|Edit",
        "hooks": [{
          "type": "command",
          "command": "command -v codedna >/dev/null 2>&1 && codedna context --hook 2>/dev/null || true",
          "timeout": 5
        }]
      }
    ],
    "PostToolUse": [
      {
        "matcher": "Write",
        "hooks": [{ "type": "command", "command": "bash tools/claude_hook_codedna.sh", "timeout": 10, "statusMessage": "CodeDNA v0.9 — validating annotations..." }]
      },
      {
        "matcher": "Edit",
        "hooks": [{ "type": "command", "command": "bash tools/claude_hook_codedna.sh", "timeout": 10, "statusMessage": "CodeDNA v0.9 — validating annotations..." }]
      }
    ],
    "Stop": [
      {
        "hooks": [{ "type": "command", "command": "bash tools/claude_hook_stop.sh", "timeout": 5, "statusMessage": "CodeDNA v0.9 — checking session end protocol..." }]
      },
      {
        "hooks": [{
          "type": "command",
          "command": "echo '{\"systemMessage\": \"[CodeDNA] Remember: update .codedna with a new agent_sessions entry (agent, provider, date, session_id, task, changed, visited, message).\"}'",
          "timeout": 5
        }]
      }
    ]
  }
}
'''


def cmd_install(repo_root: Path, tools: list[str], skip_hook: bool = False,
                skip_prompt: bool = False,
                with_wiki_sync: Optional[bool] = None) -> int:
    """Setup CodeDNA in a project: pre-commit hook + AI tool prompt + .codedna.

    Rules:   Never overwrite an existing pre-commit hook without --force.
             Always create .codedna if missing.
             Prompt files are fetched from GitHub raw; fall back to a minimal template on network error.
             with_wiki_sync is tri-state: True → install, False → skip,
             None → prompt interactively if stdin is a TTY (else skip).
             The post-commit wiki-sync hook is opt-in by design — it leaves
             docs/codedna-wiki.md as an unstaged change after every commit,
             which is friendly for users who want auto-sync but surprising
             for users who don't, so we never enable it silently.
             Same skip-on-existing-hook discipline as the pre-commit hook —
             never clobbers a hook the user already authored.
    """
    import stat
    import urllib.request

    str_raw_base_url = "https://raw.githubusercontent.com/Larens94/codedna/main/integrations"

    print("CodeDNA v0.9 — Project Setup")
    print(f"  Target: {repo_root}")
    print()

    int_count_installed = 0

    # 1. Git pre-commit hook
    if not skip_hook:
        path_git_dir = repo_root / ".git"
        if not path_git_dir.is_dir():
            print("  WARNING: Not a git repository — skipping pre-commit hook")
        else:
            path_hooks_dir = path_git_dir / "hooks"
            path_hooks_dir.mkdir(exist_ok=True)
            path_hook = path_hooks_dir / "pre-commit"

            if path_hook.exists():
                str_existing_content = path_hook.read_text(encoding="utf-8", errors="replace")
                if "CodeDNA" in str_existing_content:
                    print("  SKIP  pre-commit hook (CodeDNA hook already installed)")
                else:
                    print("  SKIP  pre-commit hook (existing hook found — won't overwrite)")
                    print("        To add manually, append CodeDNA validation to your hook")
            else:
                path_hook.write_text(_PRE_COMMIT_HOOK, encoding="utf-8")
                path_hook.chmod(path_hook.stat().st_mode | stat.S_IEXEC)
                print("  OK    pre-commit hook installed")
                int_count_installed += 1

    # 1b. Optional post-commit wiki sync hook
    # Tri-state resolution: True → install, False → skip, None → prompt if TTY.
    if with_wiki_sync is None:
        if sys.stdin.isatty() and sys.stdout.isatty():
            try:
                str_answer = input(
                    "  ?     Install post-commit hook to auto-sync "
                    "`docs/codedna-wiki.md` after every commit? [y/N] "
                ).strip().lower()
            except (EOFError, KeyboardInterrupt):
                str_answer = ""
            with_wiki_sync = str_answer in ("y", "yes")
        else:
            # Non-interactive context (CI, piped install) → safe default: skip.
            # Use --with-wiki-sync to enable explicitly in CI scripts.
            with_wiki_sync = False

    if with_wiki_sync:
        path_git_dir = repo_root / ".git"
        if not path_git_dir.is_dir():
            print("  WARNING: Not a git repository — skipping post-commit wiki sync hook")
        else:
            path_hooks_dir = path_git_dir / "hooks"
            path_hooks_dir.mkdir(exist_ok=True)
            path_post_hook = path_hooks_dir / "post-commit"

            if path_post_hook.exists():
                str_existing_post = path_post_hook.read_text(encoding="utf-8", errors="replace")
                if "CodeDNA" in str_existing_post:
                    print("  SKIP  post-commit wiki hook (CodeDNA hook already installed)")
                else:
                    print("  SKIP  post-commit wiki hook (existing hook found — won't overwrite)")
                    print("        To add manually, append `codedna wiki sync . --out docs/codedna-wiki.md` to your hook")
            else:
                path_post_hook.write_text(_POST_COMMIT_WIKI_HOOK, encoding="utf-8")
                path_post_hook.chmod(path_post_hook.stat().st_mode | stat.S_IEXEC)
                print("  OK    post-commit wiki sync hook installed")
                int_count_installed += 1

    # 2. AI tool prompt files + hooks
    if not skip_prompt:
        # Auto-include hooks for base tools (e.g. "opencode" → also install "opencode-hooks")
        expanded_tools = list(tools)
        for tool in tools:
            if tool in _TOOL_HOOKS_MAP:
                hooks_variant = _TOOL_HOOKS_MAP[tool]
                if hooks_variant not in expanded_tools:
                    expanded_tools.append(hooks_variant)

        for tool in expanded_tools:
            # Gestione hook-based tools (claude-hooks, cursor-hooks, etc.)
            if tool in _HOOK_INSTALLERS:
                int_count_installed += _HOOK_INSTALLERS[tool](repo_root)
                continue

            if tool not in _TOOL_FILES:
                print(f"  SKIP  {tool} (unknown tool)")
                continue

            # Rules: _TOOL_FILES values are either a single (remote, local)
            # tuple or a list of such tuples for multi-file tools (e.g. Antigravity
            # ships AGENTS.md + .agent/workflows/codedna.md).
            spec = _TOOL_FILES[tool]
            list_tuple_files = spec if isinstance(spec, list) else [spec]

            for str_remote_name, str_local_path in list_tuple_files:
                path_dest = repo_root / str_local_path

                if path_dest.exists():
                    print(f"  SKIP  {tool} ({str_local_path} already exists)")
                    continue

                # Create parent dirs if needed (e.g. .github/, .agent/workflows/)
                path_dest.parent.mkdir(parents=True, exist_ok=True)

                str_url = f"{str_raw_base_url}/{str_remote_name}"
                try:
                    urllib.request.urlretrieve(str_url, str(path_dest))
                    print(f"  OK    {tool} -> {str_local_path}")
                    int_count_installed += 1
                except Exception as e:
                    print(f"  FAIL  {tool} — could not fetch {str_url}: {e}")

    # 3. .codedna manifest
    path_codedna = repo_root / ".codedna"
    if path_codedna.exists():
        print("  SKIP  .codedna (already exists)")
    else:
        # Rules: prefer project name from build files (go.mod, package.json, pom.xml…)
        #        over plain directory name — avoids generic names like 'src' or 'app'.
        meta = _detect_project_meta(repo_root)
        str_project_name = meta["name"] or repo_root.name
        if meta["stack"]:
            print(f"  INFO  stack detected: {', '.join(meta['stack'])}")
        mutate_manifest(
            path_codedna,
            lambda _content: _CODEDNA_TEMPLATE.format(project_name=str_project_name),
        )
        print(f"  OK    .codedna created (project: {str_project_name})")
        int_count_installed += 1

    # Summary
    print()
    if int_count_installed > 0:
        print(f"Done — {int_count_installed} component(s) installed.")
    else:
        print("Nothing to install — CodeDNA is already set up.")

    print()
    print("Next steps:")
    print("  codedna init . --no-llm         # annotate code (free, no API key)")
    print("  codedna init .                  # annotate with AI-generated rules:")
    print("  codedna manifest .              # generate .codedna package map")
    print("  codedna check .                 # verify coverage")
    return 0


# ── Manifest command (Level 0) ────────────────────────────────────────────────

# Manifest-specific skip set — superset of _DEFAULT_SKIP_DIRS plus coverage
# artefacts (which are noise for L0 package detection but legitimate source
# in other contexts, so they don't belong in the canonical baseline).
_MANIFEST_SKIP = frozenset(_DEFAULT_SKIP_DIRS | {"coverage", "htmlcov"})

_MANIFEST_PKG_DEPTH = 3


def _is_package_marker(f: Path) -> bool:
    """Return True if `f` marks its parent directory as a "package".

    Rules:   Python: any `__init__.py` is the canonical marker.
             Go: the directory IS the package (no marker file in Go), so any
             .go file (excluding *_test.go) promotes its parent dir.
             Other languages currently fall through to the fallback in
             _detect_packages — extend here when adding language-specific markers.
             Issue #11: pre-fix only `__init__.py` counted, so Go-only dirs
             were silently bucketed under '(root)'.
    """
    if f.name == "__init__.py":
        return True
    if f.suffix == ".go" and not f.stem.endswith("_test"):
        return True
    return False


def _detect_packages(files: list[Path], root: Path) -> dict[str, list[str]]:
    """Group source files by nearest ancestor package directory.

    Rules:   A 'package' is any directory whose marker file is present
             (see _is_package_marker), capped at _MANIFEST_PKG_DEPTH path
             components to avoid explosion in deeply nested monorepos.
             Files are assigned to the deepest ancestor package (within depth cap).
             Files with no ancestor package go under '' (root).
             Directories matching _MANIFEST_SKIP are excluded at any depth.
             Fallback: when no marker exists anywhere (non-Python/Go projects or
             codebases without package markers), group by first path segment (legacy behaviour).
    """
    pkg_dirs: set[str] = set()
    for f in files:
        if not _is_package_marker(f):
            continue
        try:
            parts = f.parent.relative_to(root).parts
        except ValueError:
            continue
        if not parts:
            continue
        if any(p in _MANIFEST_SKIP for p in parts):
            continue
        capped = parts[:_MANIFEST_PKG_DEPTH]
        pkg_dirs.add("/".join(capped))

    pkgs: dict[str, list[str]] = {}
    for f in files:
        try:
            rel = f.relative_to(root)
        except ValueError:
            continue
        parts = rel.parts
        if any(p in _MANIFEST_SKIP for p in parts):
            continue

        if pkg_dirs:
            best = ""
            # Walk ancestors file → root, pick deepest within pkg_dirs (and depth cap)
            for i in range(min(len(parts) - 1, _MANIFEST_PKG_DEPTH), 0, -1):
                candidate = "/".join(parts[:i])
                if candidate in pkg_dirs:
                    best = candidate
                    break
            pkg = best
        else:
            pkg = parts[0] if len(parts) > 1 else ""
            if pkg in _MANIFEST_SKIP:
                continue

        pkgs.setdefault(pkg, []).append(str(rel))
    return pkgs


def _package_depends_on(pkg: str, pkg_files: list[str],
                         infos: dict[str, "FileInfo"],
                         pkg_keys: set[str]) -> list[str]:
    """Derive inter-package dependencies from import graph.

    Rules:   pkg A depends_on pkg B when any file in A imports from any file in B.
             Self-dependencies are excluded.
             pkg_keys is the full set of detected packages — used to resolve each
             imported file to its deepest ancestor package (matches _detect_packages logic).
             Falls back to first path segment when no matching pkg_key is found.
    """
    deps: set[str] = set()
    for rel in pkg_files:
        info = infos.get(rel)
        if not info:
            continue
        for dep_rel in info.deps:
            dep_parts = Path(dep_rel).parts
            if any(p in _MANIFEST_SKIP for p in dep_parts):
                continue
            dep_pkg = ""
            if pkg_keys:
                for i in range(min(len(dep_parts) - 1, _MANIFEST_PKG_DEPTH), 0, -1):
                    candidate = "/".join(dep_parts[:i])
                    if candidate in pkg_keys:
                        dep_pkg = candidate
                        break
            else:
                dep_pkg = dep_parts[0] if len(dep_parts) > 1 else ""
            if dep_pkg and dep_pkg != pkg:
                deps.add(dep_pkg + "/")
    return sorted(deps)


def _key_files(pkg_files: list[str], ub_graph: dict[str, dict],
               infos: dict[str, "FileInfo"], n: int = 5) -> list[str]:
    """Return up to n most-imported (most-referenced) files in a package.

    Rules:   Rank by number of importers in ub_graph; fall back to export count.
             Only return the filename (not full relative path) for readability.
             Deduplicate by filename — skip if same name already included.
    """
    scored: list[tuple[int, str]] = []
    for rel in pkg_files:
        importers = len(ub_graph.get(rel, {}))
        exports = len(infos[rel].exports) if rel in infos else 0
        scored.append((importers * 10 + exports, rel))
    scored.sort(reverse=True)
    seen_names: set[str] = set()
    result: list[str] = []
    for _, rel in scored:
        name = Path(rel).name
        if name not in seen_names:
            seen_names.add(name)
            result.append(name)
        if len(result) >= n:
            break
    return result


def _exports_sample(pkg_files: list[str], infos: dict[str, "FileInfo"]) -> str:
    """Build a compact exports summary for LLM context."""
    parts = []
    for rel in sorted(pkg_files)[:6]:
        info = infos.get(rel)
        if info and info.exports:
            parts.append(f"{Path(rel).name}: {', '.join(info.exports[:4])}")
    return " | ".join(parts)


def _detect_project_meta(root: Path) -> dict:
    """Read project-level build files to extract name, description, and stack.

    Rules:   Priority order: go.mod > package.json > pom.xml > settings.gradle(.kts) >
             build.gradle(.kts) > Gemfile. First match wins for name/description.
             stack: always lists ALL detected build files — a project can be multi-language.
             Returns {name: str, description: str, stack: list[str]} — values may be empty.
             Never raises — returns all-empty on any read/parse error.
    """
    import re as _re
    import json as _json

    name = ""
    description = ""
    stack: list[str] = []

    # ── go.mod ────────────────────────────────────────────────────────────────
    go_mod = root / "go.mod"
    if go_mod.exists():
        stack.append("go")
        if not name:
            try:
                text = go_mod.read_text(encoding="utf-8", errors="replace")
                m = _re.search(r"^module\s+(\S+)", text, _re.MULTILINE)
                if m:
                    # Use last path segment of module path as project name
                    name = m.group(1).rstrip("/").split("/")[-1]
            except OSError:
                # go.mod unreadable — leave name empty, caller falls back to dir name
                pass

    # ── package.json ─────────────────────────────────────────────────────────
    pkg_json = root / "package.json"
    if pkg_json.exists():
        stack.append("nodejs")
        if not name:
            try:
                data = _json.loads(pkg_json.read_text(encoding="utf-8", errors="replace"))
                name = data.get("name", "").lstrip("@").split("/")[-1]
                description = data.get("description", "")
            except (OSError, ValueError):
                # package.json unreadable or malformed JSON — skip meta extraction
                pass

    # ── pom.xml ───────────────────────────────────────────────────────────────
    pom_xml = root / "pom.xml"
    if pom_xml.exists():
        stack.append("java-maven")
        if not name:
            try:
                text = pom_xml.read_text(encoding="utf-8", errors="replace")
                m = _re.search(r"<artifactId>\s*([^<]+)\s*</artifactId>", text)
                if m:
                    name = m.group(1).strip()
                if not description:
                    m = _re.search(r"<description>\s*([^<]+)\s*</description>", text)
                    if m:
                        description = m.group(1).strip()
            except OSError:
                # pom.xml unreadable — skip meta extraction
                pass

    # ── settings.gradle / settings.gradle.kts ────────────────────────────────
    for settings_file in (root / "settings.gradle.kts", root / "settings.gradle"):
        if settings_file.exists():
            lang = "kotlin-gradle" if settings_file.suffix == ".kts" else "java-gradle"
            if lang not in stack:
                stack.append(lang)
            if not name:
                try:
                    text = settings_file.read_text(encoding="utf-8", errors="replace")
                    # rootProject.name = "myapp" or rootProject.name = 'myapp'
                    m = _re.search(r'rootProject\.name\s*=\s*["\']([^"\']+)["\']', text)
                    if m:
                        name = m.group(1).strip()
                except OSError:
                    # settings.gradle unreadable — skip meta extraction
                    pass
            break  # only read one settings file

    # ── build.gradle / build.gradle.kts (fallback when no settings.gradle) ───
    for build_file in (root / "build.gradle.kts", root / "build.gradle"):
        if build_file.exists():
            lang = "kotlin-gradle" if build_file.suffix == ".kts" else "java-gradle"
            if lang not in stack:
                stack.append(lang)
            if not name:
                try:
                    text = build_file.read_text(encoding="utf-8", errors="replace")
                    # group = "com.example" or rootProject.name = "..."
                    m = _re.search(r'rootProject\.name\s*=\s*["\']([^"\']+)["\']', text)
                    if not m:
                        m = _re.search(r'\bgroup\s*=\s*["\']([^"\']+)["\']', text)
                    if m:
                        name = m.group(1).strip().split(".")[-1]
                except OSError:
                    # build.gradle unreadable — skip meta extraction
                    pass
            break

    # ── Gemfile ────────────────────────────────────────────────────────────────
    gemfile = root / "Gemfile"
    if gemfile.exists():
        stack.append("ruby")
        # Gemfile has no project name — use directory name as fallback later

    # ── Cargo.toml ────────────────────────────────────────────────────────────
    cargo = root / "Cargo.toml"
    if cargo.exists():
        stack.append("rust")
        if not name:
            try:
                text = cargo.read_text(encoding="utf-8", errors="replace")
                m = _re.search(r'^\s*name\s*=\s*"([^"]+)"', text, _re.MULTILINE)
                if m:
                    name = m.group(1).strip()
                if not description:
                    m = _re.search(r'^\s*description\s*=\s*"([^"]+)"', text, _re.MULTILINE)
                    if m:
                        description = m.group(1).strip()
            except OSError:
                # Cargo.toml unreadable — skip meta extraction
                pass

    return {"name": name, "description": description, "stack": stack}


def _read_existing_codedna(codedna_path: Path) -> dict:
    """Read existing .codedna and extract fields we want to preserve.

    Rules:   Preserves project:, description:, agent_sessions:, cross_cutting_patterns:,
             and the top-level exclude: list (both for round-trip preservation in
             exclude_block and as a parsed list in excludes).
             Uses simple line-based parsing — no PyYAML dependency.
             Returns defaults if file does not exist.
    """
    defaults = {
        "project": codedna_path.parent.name,
        "description": "",
        "agent_sessions_block": "",
        "cross_cutting_block": "cross_cutting_patterns: {}\n",
        "exclude_block": "",
        "excludes": [],
    }
    if not codedna_path.exists():
        return defaults

    content = codedna_path.read_text(encoding="utf-8")

    # Extract project:
    import re as _re
    m = _re.search(r"^project:\s*(.+)$", content, _re.MULTILINE)
    if m:
        defaults["project"] = m.group(1).strip().strip('"')

    m = _re.search(r'^description:\s*"?(.+?)"?\s*$', content, _re.MULTILINE)
    if m:
        defaults["description"] = m.group(1).strip()

    # Extract exclude: list — supports flow form `exclude: [a, b]` and
    # block form `exclude:\n  - a\n  - b`.
    excludes, exclude_block = _parse_exclude_field(content)
    defaults["excludes"] = excludes
    defaults["exclude_block"] = exclude_block

    # Extract agent_sessions block (everything from 'agent_sessions:' to end or next top-level key)
    m = _re.search(r"(^agent_sessions:.*)", content, _re.MULTILINE | _re.DOTALL)
    if m:
        defaults["agent_sessions_block"] = m.group(1)

    # Extract cross_cutting_patterns block
    m = _re.search(r"(^cross_cutting_patterns:.*?)(?=^agent_sessions:|$)",
                   content, _re.MULTILINE | _re.DOTALL)
    if m:
        defaults["cross_cutting_block"] = m.group(1).rstrip() + "\n"

    return defaults


def _parse_exclude_field(content: str) -> tuple[list[str], str]:
    """Extract top-level `exclude:` from a .codedna YAML-like string.

    Rules:   Recognises two forms:
             (a) flow:  `exclude: ["a/**", "b/**"]`
             (b) block: `exclude:\\n  - "a/**"\\n  - "b/**"`
             Returns (patterns_list, raw_block_text). raw_block_text is the
             verbatim source slice — used by _write_codedna to round-trip
             the field on manifest regeneration without losing comments
             or formatting.
             Returns ([], "") if no exclude: key present.
             Strips surrounding quotes from each pattern.
    """
    import re as _re

    # Flow form: exclude: [a, b, c]
    m = _re.search(r"^exclude:\s*\[(.*?)\]\s*$", content, _re.MULTILINE)
    if m:
        raw_block = m.group(0) + "\n"
        items = [it.strip().strip('"\'') for it in m.group(1).split(",")]
        return [it for it in items if it], raw_block

    # Block form:
    #   exclude:
    #     - "pattern1"
    #     - "pattern2"
    m = _re.search(
        r"^exclude:\s*\n((?:^[ \t]+-[ \t]+.+\n?)+)",
        content,
        _re.MULTILINE,
    )
    if m:
        raw_block = m.group(0).rstrip() + "\n"
        items_raw = _re.findall(r"^[ \t]+-[ \t]+(.+?)\s*$", m.group(1), _re.MULTILINE)
        items = [it.strip().strip('"\'') for it in items_raw]
        return [it for it in items if it], raw_block

    return [], ""


def _read_codedna_excludes(root: Path) -> list[str]:
    """Return exclude patterns declared in `<root>/.codedna`.

    Rules:   Thin wrapper over _read_existing_codedna for the dispatch layer
             in main() — merges with --exclude CLI flag additively.
             Returns [] when .codedna missing or has no exclude: field.
             Patterns follow fnmatch semantics, identical to --exclude.
    """
    return _read_existing_codedna(root / ".codedna").get("excludes", [])


def _write_codedna(
    codedna_path: Path,
    project: str,
    description: str,
    packages: dict[str, dict],  # {pkg_name: {purpose, key_files, depends_on}}
    cross_cutting_block: str,
    agent_sessions_block: str,
    dry_run: bool,
    exclude_block: str = "",
) -> str:
    """Serialise .codedna to YAML-like string and optionally write it.

    Rules:   agent_sessions: block is always appended last and never modified.
             cross_cutting_patterns: is preserved from existing file.
             exclude: block (top-level, optional) is preserved verbatim from the
             existing file when present — manifest never invents or drops it.
             packages: section is fully regenerated on every manifest run.
             Returns the generated content string regardless of dry_run.
    """
    lines = [
        "# .codedna — CodeDNA project manifest (auto-generated by codedna manifest)",
        f"project: {project}",
    ]
    if description:
        lines.append(f'description: "{description}"')
    if exclude_block:
        lines.append("")
        lines.append(exclude_block.rstrip())
    lines += ["", "packages:"]

    for pkg_name, data in sorted(packages.items()):
        display = (pkg_name + "/") if pkg_name else "(root)"
        lines.append(f"  {display}:")
        lines.append(f'    purpose: "{data["purpose"]}"')
        if data.get("key_files"):
            kf = ", ".join(data["key_files"])
            lines.append(f"    key_files: [{kf}]")
        if data.get("depends_on"):
            do = ", ".join(data["depends_on"])
            lines.append(f"    depends_on: [{do}]")
        lines.append("")

    lines.append(cross_cutting_block.rstrip())
    lines.append("")

    lines.append("agent_sessions: []")
    lines.append("")

    content = "\n".join(lines)
    content = replace_agent_sessions(content, parse_agent_sessions(agent_sessions_block))
    if not dry_run:
        # Rules: merge the latest session cache while holding the common manifest
        # lock. A concurrent `session append` must never be lost by regeneration.
        def _merge_manifest(current: str) -> str:
            # Preserve the user's top-level comments, custom keys, ordering, and
            # metadata after agent_sessions; manifest owns only packages.
            merged = replace_top_level_section(current, content, "packages") if current else content
            return replace_agent_sessions(
                merged,
                parse_agent_sessions(current) or parse_agent_sessions(content),
            )
        content = mutate_manifest(codedna_path, _merge_manifest)
    return content


def cmd_manifest(
    target: Path,
    repo_root: Optional[Path],
    model: str,
    no_llm: bool,
    dry_run: bool,
    api_key: Optional[str],
    verbose: bool,
    extensions: Optional[list[str]],
    exclude: Optional[list[str]] = None,
):
    """Generate or update .codedna (Level 0 manifest) from codebase structure.

    Rules:   agent_sessions: is a bounded recent cache; regeneration preserves and prunes it.
             packages: section is regenerated on every run (authoritative from code).
             cross_cutting_patterns: is preserved from existing file unchanged.
             LLM is used only for package purpose: descriptions.
    """
    effective_root = repo_root or target
    all_exts = _normalize_extensions(extensions)
    codedna_path = effective_root / ".codedna"
    excl = exclude or []

    print("CodeDNA Manifest  (Level 0)")
    print(f"Root    {effective_root}")
    print(f"Mode    {'DRY RUN' if dry_run else 'WRITE'}")
    print(f"LLM     {'disabled' if no_llm else model}")
    print()

    # Scan Python files for AST-based import graph
    py_files = collect_files(target, excl, extensions=[".py"])
    infos: dict[str, FileInfo] = {}
    for f in py_files:
        info = scan_file(f, effective_root)
        if info.parseable:
            infos[info.rel] = info

    # Also collect non-Python files — populate infos via language adapters so
    # build_used_by() can include their deps in the cross-file graph.
    # Rules: keep Python authoritative on conflicts (same rel path wins Python).
    lang_exts = [e for e in all_exts if e != ".py"]
    all_files = list(py_files)
    for e in lang_exts:
        adapter = get_adapter(e)
        if adapter is None:
            continue
        lang_files = collect_files(target, excl, extensions=[e])
        all_files.extend(lang_files)
        for f in lang_files:
            try:
                info = scan_file_lang(f, effective_root, adapter)
            except Exception:
                continue
            if info.parseable and info.rel not in infos:
                infos[info.rel] = info

    ub_graph = build_used_by(infos)

    pkg_map = _detect_packages(all_files, effective_root)
    if not pkg_map:
        print("No source files found.")
        return 1

    print(f"Packages detected: {len(pkg_map)}")
    for pkg, files in sorted(pkg_map.items()):
        print(f"  {pkg or '(root)':20s}  {len(files)} files")
    print()

    # LLM for package purposes
    llm: Optional[LLM] = None
    if not no_llm:
        try:
            llm = LLM(model=model, api_key=api_key)
        except Exception as e:
            print(f"  Warning: LLM unavailable ({e}). purpose: will be generated from file names.")

    # Build package data
    existing = _read_existing_codedna(codedna_path)

    # Enrich project name/description from build files when .codedna has no values yet.
    # Rules: only fills in blanks — never overwrites a description the user already wrote.
    proj_meta = _detect_project_meta(effective_root)
    if proj_meta["stack"]:
        print(f"Stack detected: {', '.join(proj_meta['stack'])}")
    if proj_meta["name"] and existing["project"] == effective_root.name:
        existing["project"] = proj_meta["name"]
    if not existing["description"] and proj_meta["description"]:
        existing["description"] = proj_meta["description"]

    packages: dict[str, dict] = {}
    llm_calls = 0

    pkg_keys = set(pkg_map.keys())
    for pkg, files in sorted(pkg_map.items()):
        kf = _key_files(files, ub_graph, infos)
        deps = _package_depends_on(pkg, files, infos, pkg_keys)
        exports_sample = _exports_sample(files, infos)

        # Purpose: LLM or fallback
        if llm:
            try:
                purpose = llm.package_purpose(pkg or "root", kf, exports_sample)
                llm_calls += 1
            except Exception as e:
                print(f"  Warning: LLM call failed ({e}). Falling back to file-name heuristic.")
                llm = None  # disable for remaining packages
                names = [Path(f).stem.replace("_", " ") for f in files[:3]]
                purpose = f"{', '.join(names)} module" if names else f"{pkg} package"
        else:
            # Fallback: derive from key file names
            names = [Path(f).stem.replace("_", " ") for f in files
                     if Path(f).stem not in ("__init__", "__main__")][:3]
            purpose = f"{', '.join(names)} module" if names else f"{pkg} package"

        packages[pkg] = {
            "purpose": purpose,
            "key_files": kf,
            "depends_on": deps,
        }

        if verbose:
            print(f"  {pkg or '(root)'}/")
            print(f"    purpose:    {purpose}")
            print(f"    key_files:  {kf}")
            if deps:
                print(f"    depends_on: {deps}")

    # Write
    content = _write_codedna(
        codedna_path=codedna_path,
        project=existing["project"],
        description=existing["description"],
        packages=packages,
        cross_cutting_block=existing["cross_cutting_block"],
        agent_sessions_block=existing["agent_sessions_block"],
        dry_run=dry_run,
        exclude_block=existing.get("exclude_block", ""),
    )

    print()
    print("=" * 50)
    print(f"Packages   {len(packages)}")
    print(f"LLM calls  {llm_calls}")
    if dry_run:
        print()
        print("Dry run — .codedna not written. Preview:")
        print()
        print(content[:1200])
    else:
        print(f"Written    {codedna_path}")
    return 0


_SELF_UPDATE_REPO_URL = "git+https://github.com/Larens94/codedna.git"


def cmd_self_update(*, force: bool = False, check_only: bool = False) -> int:
    """Upgrade the CodeDNA CLI in-place via pip from the GitHub repo.

    Rules:   Detect editable installs (dev checkout) and refuse to overwrite them
             unless --force is passed — pip --force-reinstall on an editable install
             would clobber the dev environment with the released version.
             Use sys.executable to invoke pip from the same interpreter that is
             running the CLI — avoids upgrading a different Python installation.
    """
    import subprocess
    try:
        from importlib.metadata import PackageNotFoundError, version  # py3.8+
    except ImportError:  # pragma: no cover
        from importlib_metadata import PackageNotFoundError, version  # type: ignore

    try:
        current = version("codedna")
    except PackageNotFoundError:
        current = "unknown"

    pkg_dir = Path(__file__).resolve().parent.parent
    is_editable = (pkg_dir / "pyproject.toml").exists() and (pkg_dir / ".git").exists()

    print(f"Current version: {current}")

    if check_only:
        print("Run 'codedna self-update' to upgrade to the latest commit on main.")
        return 0

    if is_editable and not force:
        print()
        print("CodeDNA appears to be installed in editable/dev mode at:")
        print(f"  {pkg_dir}")
        print()
        print("Refusing to overwrite a dev checkout. Options:")
        print(f"  - pull latest from the dev checkout:  cd {pkg_dir} && git pull")
        print("  - force pip upgrade anyway:           codedna self-update --force")
        return 1

    cmd = [sys.executable, "-m", "pip", "install", "--upgrade",
           "--force-reinstall", _SELF_UPDATE_REPO_URL]
    print(f"Running: {' '.join(cmd)}")
    print()
    result = subprocess.run(cmd)
    if result.returncode != 0:
        print(f"\npip exited with code {result.returncode}", file=sys.stderr)
        return result.returncode

    try:
        new_version = version("codedna")
    except PackageNotFoundError:
        new_version = "unknown"

    print()
    print(f"✓ CodeDNA updated: {current} → {new_version}")
    print("  Restart your shell session to use the new version.")
    return 0


def main():
    """Parse CLI arguments and dispatch exactly one CodeDNA command.

    Rules:   Read-only commands must not mutate project files; every .codedna
             mutation routes through the shared manifest lock.
    """
    p = argparse.ArgumentParser(
        prog="codedna",
        description="CodeDNA v0.9 — in-source annotation protocol",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subs = p.add_subparsers(dest="command", metavar="COMMAND")
    subs.required = True

    # ── install ───────────────────────────────────────────────────────────────
    install_p = subs.add_parser(
        "install",
        help="Setup CodeDNA in a project (pre-commit hook + AI tool prompt + .codedna)",
        description=(
            "One-command setup for any project. Installs:\n"
            "  1. Git pre-commit hook (multi-language validation)\n"
            "  2. AI tool prompt file (CLAUDE.md, .cursorrules, etc.)\n"
            "  3. .codedna project manifest\n\n"
            "Auto-detects which AI tools are in use. Override with --tools.\n\n"
            "Examples:\n"
            "  codedna install                          # auto-detect tools\n"
            "  codedna install --tools codex opencode    # specific tools\n"
            "  codedna install --tools all               # all supported tools\n"
            "  codedna install --skip-hook               # prompt files only\n"
            "  codedna install --skip-prompt              # hook only"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    install_p.add_argument(
        "--path", type=Path, default=Path("."),
        help="Project root (default: current directory)",
    )
    install_p.add_argument(
        "--tools", nargs="*", default=None,
        help="AI tools: claude codex aider cursor copilot cline windsurf roo opencode agents, their supported *-hooks variants, or all (default: auto-detect). 'agents' installs the Antigravity workflow.",
    )
    install_p.add_argument("--skip-hook", action="store_true", help="Skip pre-commit hook installation")
    install_p.add_argument("--skip-prompt", action="store_true", help="Skip AI tool prompt installation")
    wiki_sync_grp = install_p.add_mutually_exclusive_group()
    wiki_sync_grp.add_argument(
        "--with-wiki-sync", action="store_true",
        help="Install a post-commit hook that runs `codedna wiki sync . --out docs/codedna-wiki.md` (non-blocking).",
    )
    wiki_sync_grp.add_argument(
        "--no-wiki-sync", action="store_true",
        help="Skip the post-commit wiki-sync hook even if running interactively (suppresses the prompt).",
    )

    # ── init ──────────────────────────────────────────────────────────────────
    init_p = subs.add_parser(
        "init",
        help="First-time annotation of a project (L1 module headers + L2 function Rules:)",
        description=(
            "Scan every Python file under PATH and add CodeDNA annotations:\n"
            "  L1  Module docstring with exports:, used_by:, rules:, agent:\n"
            "  L2  Rules: docstrings on non-trivial public functions\n\n"
            "Already-annotated files are skipped unless --force is given.\n"
            "Run once when onboarding a project, then use `codedna update` for changes."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_common_args(init_p)
    init_p.add_argument("--force", action="store_true", help="Re-annotate files that already have CodeDNA headers")

    # ── mode ──────────────────────────────────────────────────────────────────
    mode_p = subs.add_parser(
        "mode",
        help="Get or set the CodeDNA mode (human, semi, agent)",
        description=(
            "All modes include full L1+L2 annotations. The difference:\n"
            "  human  — no message:, no semantic naming\n"
            "  semi   — + message: inter-agent chat (default)\n"
            "  agent  — + message: + semantic variable naming\n\n"
            "Examples:\n"
            "  codedna mode              # show current mode\n"
            "  codedna mode semi         # set mode to semi\n"
            "  codedna mode agent        # set mode to agent"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode_p.add_argument("value", nargs="?", choices=["human", "semi", "agent"],
                        help="Mode to set (omit to show current)")
    mode_p.add_argument("--path", type=Path, default=Path("."),
                        help="Project root (default: current directory)")

    # ── session ───────────────────────────────────────────────────────────────
    session_p = subs.add_parser(
        "session",
        help="Append or prune the recent agent session cache in .codedna",
        description=(
            "Canonical, concurrency-safe writer for agent_sessions. Git trailers remain\n"
            "the complete audit log; .codedna retains only max_agent_sessions entries."
        ),
    )
    session_sub = session_p.add_subparsers(dest="session_command", metavar="SESSION_COMMAND")
    session_append = session_sub.add_parser("append", help="Append one canonical session entry")
    session_append.add_argument("--path", type=Path, default=Path("."), help="Project root")
    session_append.add_argument("--agent", required=True)
    session_append.add_argument("--provider", required=True)
    session_append.add_argument("--date", default=None, help="ISO date (default: today)")
    session_append.add_argument("--session-id", required=True)
    session_append.add_argument("--task", required=True)
    session_append.add_argument("--changed", nargs="*", default=[])
    session_append.add_argument("--visited", nargs="*", default=[])
    session_append.add_argument("--message", required=True)
    session_prune = session_sub.add_parser("prune", help="Enforce session retention")
    session_prune.add_argument("--path", type=Path, default=Path("."), help="Project root")
    session_prune.add_argument("--keep", type=int, default=None,
                               help="Override max_agent_sessions for this prune")

    # ── update ────────────────────────────────────────────────────────────────
    update_p = subs.add_parser(
        "update",
        help="Annotate files that are missing CodeDNA headers (incremental)",
        description=(
            "Like `init` but only processes files that are not yet annotated.\n"
            "Use after adding new files or after `git checkout` on unannotated branches."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_common_args(update_p)

    # ── check ─────────────────────────────────────────────────────────────────
    check_p = subs.add_parser(
        "check",
        help="Report annotation coverage without modifying files",
        description="Prints coverage stats. Exits 0 if fully annotated, 1 otherwise.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    check_p.add_argument("path", type=Path, help="File or directory to check")
    check_p.add_argument("--repo-root", type=Path, default=None)
    check_p.add_argument("--exclude", nargs="*", default=[])
    check_p.add_argument(
        "--extensions", nargs="*", default=None, metavar="EXT",
        help=f"Extra extensions to check. Supported: {', '.join(SUPPORTED_EXTENSIONS)}",
    )
    check_p.add_argument(
        "--auto", action="store_true",
        help="Auto-detect languages in the project and check all supported file types",
    )
    check_p.add_argument("-v", "--verbose", action="store_true", help="List specific files missing annotations")


    # ── refresh ──────────────────────────────────────────────────────────────
    refresh_p = subs.add_parser(
        "refresh",
        help="Refresh exports: and used_by: via AST (zero LLM cost, preserves related:/rules:/agent:/message:)",
        description=(
            "Re-scans the project and updates ONLY the structural fields:\n"
            "  - exports: recalculated from AST\n"
            "  - used_by: recalculated from import graph\n\n"
            "Preserves: rules:, agent:, message: (untouched)\n"
            "Skips: files without existing CodeDNA headers\n\n"
            "Use after refactoring, adding/removing files, or when used_by: is stale.\n"
            "Zero LLM cost — pure AST analysis."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    refresh_p.add_argument("path", type=Path, help="File or directory to refresh")
    refresh_p.add_argument("--repo-root", type=Path, default=None)
    refresh_p.add_argument("--exclude", nargs="*", default=[])
    refresh_p.add_argument("--dry-run", action="store_true", help="Preview changes without writing")
    refresh_p.add_argument("-v", "--verbose", action="store_true")

    # ── manifest ─────────────────────────────────────────────────────────────
    manifest_p = subs.add_parser(
        "manifest",
        help="Generate or update .codedna Level 0 manifest from codebase structure",
        description=(
            "Scans the project, detects packages, infers depends_on from imports,\n"
            "and writes (or updates) the .codedna manifest at the project root.\n\n"
            "Preserves: bounded agent_sessions cache and cross_cutting_patterns:\n"
            "Regenerates: packages: section on every run.\n\n"
            "Run once after `codedna init` to complete the Level 0 setup."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    manifest_p.add_argument("path", type=Path, help="Project root directory")
    manifest_p.add_argument(
        "--model", default="claude-haiku-4-5-20251001",
        help="Model for generating package purpose: descriptions",
    )
    manifest_p.add_argument("--no-llm", action="store_true",
                            help="Skip LLM — derive purpose from file names only")
    manifest_p.add_argument("--dry-run", action="store_true",
                            help="Preview .codedna without writing")
    manifest_p.add_argument("--api-key", default=None)
    manifest_p.add_argument(
        "--extensions", nargs="*", default=None, metavar="EXT",
        help="Include non-Python files in package detection (e.g. ts go php)",
    )
    manifest_p.add_argument("--exclude", nargs="*", default=[],
                            help="Glob patterns to exclude from package detection")
    manifest_p.add_argument("-v", "--verbose", action="store_true",
                            help="Show per-package details")

    # ── wiki ─────────────────────────────────────────────────────────────────
    wiki_p = subs.add_parser(
        "wiki",
        help="Generate an Obsidian-compatible wiki vault from CodeDNA annotations",
        description=(
            "Emit a flat markdown vault where each annotated source file becomes a page\n"
            "with [[wikilinks]] derived from used_by: and related: graphs.\n\n"
            "The vault is auto-generated — preserves the '<!-- AGENT NOTES -->' section\n"
            "on re-runs so agents can attach durable per-file observations.\n\n"
            "Opt-in enrichment: set wiki: docs/wiki/<file>.md in a docstring to signal\n"
            "that a file has curated extra content beyond the auto page."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    wiki_sub = wiki_p.add_subparsers(dest="wiki_command", metavar="WIKI_COMMAND")

    wiki_boot = wiki_sub.add_parser("bootstrap",
                                    help="Scaffold the wiki vault under --out (default docs/wiki)")
    wiki_boot.add_argument("path", type=Path, nargs="?", default=Path("."),
                           help="Repo root to scan (default: current dir)")
    wiki_boot.add_argument("--out", type=Path, default=Path("docs/wiki"),
                           help="Output directory for the vault (default: docs/wiki)")
    wiki_boot.add_argument(
        "--extensions", nargs="*", default=None, metavar="EXT",
        help="Limit to these extensions (default: every annotated file)",
    )

    wiki_sync = wiki_sub.add_parser(
        "sync",
        help="Regenerate docs/codedna-wiki.md (narrative project wiki, workingfm template)",
    )
    wiki_sync.add_argument("path", type=Path, nargs="?", default=Path("."),
                           help="Repo root (default: current dir)")
    wiki_sync.add_argument("--out", type=Path, default=Path("docs/codedna-wiki.md"),
                           help="Output file (default: docs/codedna-wiki.md)")

    # ── audit commands ────────────────────────────────────────────────────────
    verify_p = subs.add_parser(
        "verify", help="Detect stale exports and used_by annotations without writing",
        description=(
            "Post-edit gate for agents. Compares CodeDNA exports:/used_by: fields with source\n"
            "structure and exits 1 on drift. It never writes files or validates semantic rules.\n\n"
            "Agent workflow: codedna verify . --json\n"
            "If stale: review evidence, run `codedna refresh .`, then verify again."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    verify_p.add_argument("path", type=Path, nargs="?", default=Path("."),
                          help="File or directory to verify (default: current directory)")
    verify_p.add_argument("--extensions", nargs="*", default=None, metavar="EXT")
    verify_p.add_argument("--exclude", nargs="*", default=[])
    verify_p.add_argument("--json", action="store_true", help="Emit stable machine-readable JSON")
    verify_p.add_argument("--changed", action="store_true",
                          help="Report only files changed since --base (plus used_by entries they affect)")
    verify_p.add_argument("--base", default=None, metavar="REF",
                          help="Git ref to diff against for --changed (default: HEAD; implies --changed)")
    verify_p.add_argument("--review-rules", action="store_true",
                          help="Warn when a file body changed after its rules:/agent: lines (git blame; never fails)")

    impact_p = subs.add_parser(
        "impact", help="Show transitive dependants and rules for a file or symbol",
        description=(
            "Pre-edit gate for agents. Resolves a repo-relative file or exported symbol, then\n"
            "prints its rules and every transitive caller. Read MATCH rules first; inspect\n"
            "domain-relevant AFFECTS files before changing the public contract."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    impact_p.add_argument("query", help="Repo-relative file path or exported symbol")
    impact_p.add_argument("--path", type=Path, default=Path("."), help="Project root")
    impact_p.add_argument("--extensions", nargs="*", default=None, metavar="EXT")
    impact_p.add_argument("--exclude", nargs="*", default=[])
    impact_p.add_argument("--json", action="store_true", help="Emit stable machine-readable JSON")

    scan_p = subs.add_parser(
        "scan", help="Show the most depended-on files that have no written rule (changes nothing)",
        description=(
            "First look at any repository, with or without CodeDNA. Ranks source files by how many\n"
            "other files import them and lists those with no written rules:. Tests are excluded.\n"
            "Read-only, no API key, no setup. Exit code is 0 whatever it finds: it is not a gate."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    scan_p.add_argument("path", type=Path, nargs="?", default=Path("."),
                        help="Directory to scan (default: current directory)")
    scan_p.add_argument("--top", type=int, default=10, metavar="N", help="Files to list (default: 10)")
    scan_p.add_argument("--extensions", nargs="*", default=None, metavar="EXT")
    scan_p.add_argument("--exclude", nargs="*", default=[])
    scan_p.add_argument("--json", action="store_true", help="Emit stable machine-readable JSON")

    context_p = subs.add_parser(
        "context", help="Show the rules of a file and of every file it imports, before editing it",
        description=(
            "Pre-edit context pack for agents. Prints the file's own rules:, the rules: of each file\n"
            "it directly imports (plus the Rules: docstring of each imported symbol), and the tests\n"
            "linked to those rules with ↳ lines. Scans only the file and its imports — fast on any repo.\n\n"
            "--hook reads an agent pre-edit hook event (JSON on stdin) and prints an additionalContext\n"
            "payload; it is silent when there is nothing to add and never blocks the edit."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    context_p.add_argument("file", type=Path, nargs="?", default=None, help="Source file about to be edited")
    context_p.add_argument("--path", type=Path, default=Path("."), help="Project root")
    context_p.add_argument("--json", action="store_true", help="Emit stable machine-readable JSON")
    context_p.add_argument("--hook", action="store_true",
                           help="Read a PreToolUse hook event on stdin and emit additionalContext JSON")

    doctor_p = subs.add_parser(
        "doctor", help="Check manifest, adapters, hooks, CI, and lock configuration",
        description=(
            "Onboarding gate for agents. ERROR means the required CodeDNA setup is broken;\n"
            "WARNING identifies an optional integration. This command never changes the project."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    doctor_p.add_argument("--path", type=Path, default=Path("."), help="Project root")
    doctor_p.add_argument("--json", action="store_true", help="Emit stable machine-readable JSON")

    # ── self-update ──────────────────────────────────────────────────────────
    self_update_p = subs.add_parser(
        "self-update",
        help="Upgrade the CodeDNA CLI itself via pip from the GitHub repo",
        description=(
            "Runs `pip install --upgrade --force-reinstall git+https://github.com/Larens94/codedna.git`\n"
            "using the same Python interpreter that is running this CLI.\n\n"
            "If CodeDNA is installed in editable/dev mode (a git checkout with pyproject.toml),\n"
            "self-update refuses to overwrite it unless --force is passed.\n\n"
            "This is distinct from `codedna update`, which annotates files missing CodeDNA headers."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    self_update_p.add_argument("--check", action="store_true",
                               help="Show the current installed version and exit (no upgrade)")
    self_update_p.add_argument("--force", action="store_true",
                               help="Run pip even on an editable/dev checkout (will clobber it)")

    args = p.parse_args()

    # ── dispatch ──────────────────────────────────────────────────────────────
    if args.command == "scan":
        from codedna_tool.scan import render_scan, scan_report

        root = args.path.resolve()
        if not root.exists():
            print(f"Error: {root} does not exist", file=sys.stderr)
            return 2
        report = scan_report(root, args.extensions, list(args.exclude), args.top)
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_scan(report))
        return 0

    if args.command == "context":
        from codedna_tool.context import context_report, hook_payload, render_context

        if args.hook:
            # Rules: a hook must never fail the agent's edit — swallow bad input and exit 0.
            try:
                payload = hook_payload(args.path.resolve(), json.loads(sys.stdin.read() or "{}"))
            except (ValueError, OSError):
                payload = None
            if payload:
                print(json.dumps(payload, ensure_ascii=False))
            return 0
        if args.file is None:
            print("Error: pass the file you are about to edit", file=sys.stderr)
            return 2
        report = context_report(args.path, args.file)
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_context(report))
        return 0 if report["ok"] else 1

    if args.command in {"verify", "impact", "doctor"}:
        from codedna_tool.audit import doctor_report, impact_report, verify_repository

        root = (args.path if args.command != "verify" else args.path).resolve()
        if not root.exists():
            print(f"Error: {root} does not exist", file=sys.stderr)
            return 2
        if args.command == "verify":
            report = verify_repository(
                root, args.extensions, list(args.exclude) + _read_codedna_excludes(root),
                changed_base=(args.base or "HEAD") if (args.changed or args.base) else None,
                review_rules=args.review_rules,
            )
        elif args.command == "impact":
            report = impact_report(root, args.query, args.extensions,
                                   list(args.exclude) + _read_codedna_excludes(root))
        else:
            report = doctor_report(root)

        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        elif args.command == "verify":
            print(f"CodeDNA Verify — {report['files_checked']} files")
            for issue in report["issues"]:
                print(f"{issue['severity'].upper():7s} {issue['code']:16s} {issue['path']}")
                print(f"        {issue['evidence']}")
            int_errors = sum(1 for issue in report["issues"] if issue["severity"] == "error")
            int_warnings = len(report["issues"]) - int_errors
            str_scope = f" (changed since {report['changed_base']})" if "changed_base" in report else ""
            str_warn = f"; {int_warnings} warning(s) to review" if int_warnings else ""
            print(f"OK — structural annotations are current{str_scope}{str_warn}" if report["ok"]
                  else f"STALE — {int_errors} issue(s) found{str_scope}{str_warn}; run `codedna refresh {root}` after review")
        elif args.command == "impact":
            print(f"CodeDNA Impact — {args.query}")
            if not report["matches"]:
                print("NOT FOUND — use a repo-relative path or exact exported symbol")
            else:
                for match in report["matches"]:
                    print(f"MATCH   {match}")
                    print(f"RULES   {report['rules'][match]}")
                for item in report["dependants"]:
                    print(f"AFFECTS {item['path']}  via {item['via']}")
        else:
            print("CodeDNA Doctor")
            for check in report["checks"]:
                print(f"{check['status'].upper():7s} {check['code']:22s} {check['evidence']}")
        return 0 if report["ok"] else 1

    if args.command == "session":
        sub = getattr(args, "session_command", None)
        if sub == "append":
            codedna_path = (args.path.resolve() / ".codedna")
            if not codedna_path.exists():
                print("No .codedna found. Run: codedna install", file=sys.stderr)
                return 1
            append_session(codedna_path, {
                "agent": args.agent,
                "provider": args.provider,
                "date": args.date or date.today().isoformat(),
                "session_id": args.session_id,
                "task": args.task,
                "changed": args.changed,
                "visited": args.visited,
                "message": args.message,
            })
            print(f"Session appended: {args.session_id}")
            return 0
        if sub == "prune":
            if args.keep is not None and args.keep <= 0:
                print("Error: --keep must be greater than zero", file=sys.stderr)
                return 2
            codedna_path = (args.path.resolve() / ".codedna")
            if not codedna_path.exists():
                print("No .codedna found. Run: codedna install", file=sys.stderr)
                return 1
            prune_sessions(codedna_path, args.keep)
            print(f"Sessions pruned: keeping {args.keep or 'configured maximum'}")
            return 0
        session_p.print_help()
        return 1

    if args.command == "mode":
        codedna_path = (args.path / ".codedna").resolve()
        if not codedna_path.exists():
            if args.value:
                # Create .codedna with mode
                mutate_manifest(
                    codedna_path,
                    lambda _content: _CODEDNA_TEMPLATE.format(project_name=args.path.resolve().name).replace(
                        "mode: semi", f"mode: {args.value}"
                    ),
                )
                print(f"Created .codedna with mode: {args.value}")
            else:
                print("No .codedna found. Run: codedna install")
            return 0

        content = codedna_path.read_text(encoding="utf-8")
        if args.value:
            # Set mode
            import re
            if re.search(r"^mode:\s*\w+", content, re.MULTILINE):
                content = re.sub(r"^mode:\s*\w+.*$", f"mode: {args.value}", content, count=1, flags=re.MULTILINE)
            else:
                # Add mode after description line
                content = content.replace("\n\npackages:", f"\nmode: {args.value}\n\npackages:")
            # Re-read after taking the lock so mode cannot overwrite a concurrent
            # session append or manifest regeneration.
            def _set_mode(current: str) -> str:
                if re.search(r"^mode:\s*\w+", current, re.MULTILINE):
                    return re.sub(r"^mode:\s*\w+.*$", f"mode: {args.value}", current,
                                  count=1, flags=re.MULTILINE)
                return current.replace("\n\npackages:", f"\nmode: {args.value}\n\npackages:")
            mutate_manifest(codedna_path, _set_mode)
            print(f"Mode set to: {args.value}")
        else:
            # Show current mode
            import re
            m = re.search(r"^mode:\s*(\w+)", content, re.MULTILINE)
            if m:
                print(f"Current mode: {m.group(1)}")
            else:
                print("Mode not set. Default: semi")
                print("Set with: codedna mode <human|semi|agent>")
        return 0

    if args.command == "install":
        path_repo_root = args.path.resolve()
        if not path_repo_root.exists():
            print(f"Error: {path_repo_root} does not exist", file=sys.stderr)
            return 1

        # Resolve tools list
        if args.tools is None:
            list_str_tools = _detect_ai_tools(path_repo_root)
            if not list_str_tools:
                list_str_tools = ["codex"]  # safest cross-vendor default: instructions only
                print("  No AI tool detected — installing cross-vendor AGENTS.md")
        elif "all" in args.tools:
            list_str_tools = list(_TOOL_FILES.keys()) + list(_HOOK_INSTALLERS.keys())
        else:
            list_str_tools = list(args.tools)
            # Auto-include base prompt when -hooks variant is requested
            # e.g. claude-hooks -> also install claude (CLAUDE.md)
            for tool in args.tools:
                if tool in _HOOKS_BASE_MAP:
                    str_base_tool = _HOOKS_BASE_MAP[tool]
                    if str_base_tool not in list_str_tools:
                        list_str_tools.insert(list_str_tools.index(tool), str_base_tool)

        # Tri-state mapping: explicit flags pin True/False, otherwise None
        # falls through to the interactive prompt (or non-interactive default).
        if args.with_wiki_sync:
            wiki_sync_decision: Optional[bool] = True
        elif args.no_wiki_sync:
            wiki_sync_decision = False
        else:
            wiki_sync_decision = None
        return cmd_install(
            repo_root=path_repo_root,
            tools=list_str_tools,
            skip_hook=args.skip_hook,
            skip_prompt=args.skip_prompt,
            with_wiki_sync=wiki_sync_decision,
        )

    if args.command == "manifest":
        target = args.path.resolve()
        if not target.exists():
            print(f"Error: {target} does not exist", file=sys.stderr)
            return 1
        # Rules: auto-detect extensions when --extensions is omitted — else a
        # PHP-only project would report "No source files found" because default
        # was .py only.
        if not getattr(args, "extensions", None):
            exts = _auto_detect_extensions(target)
            print(f"Auto-detected: {', '.join(exts)}")
        else:
            exts = _normalize_extensions(args.extensions)
        # Rules: merge --exclude CLI flag with the project-wide exclude: list
        # in .codedna so a single manifest run honours both. CLI wins on
        # ordering (additive — no de-dup needed; fnmatch is idempotent).
        merged_excludes = list(args.exclude) + _read_codedna_excludes(target)
        return cmd_manifest(
            target=target,
            repo_root=target,
            model=args.model,
            no_llm=args.no_llm,
            dry_run=args.dry_run,
            api_key=args.api_key,
            verbose=args.verbose,
            extensions=exts,
            exclude=merged_excludes,
        )

    if args.command == "refresh":
        target = args.path.resolve()
        if not target.exists():
            print(f"Error: {target} does not exist", file=sys.stderr)
            return 1
        repo_root = args.repo_root.resolve() if args.repo_root else None
        merged_excludes = list(args.exclude) + _read_codedna_excludes(repo_root or target)
        return cmd_refresh(target, repo_root, merged_excludes, args.dry_run, args.verbose)

    if args.command == "self-update":
        return cmd_self_update(force=args.force, check_only=args.check)

    if args.command == "wiki":
        sub = getattr(args, "wiki_command", None)
        if sub == "bootstrap":
            from codedna_tool.wiki import build_wiki_vault
            repo_root = args.path.resolve()
            out_dir = (args.out if args.out.is_absolute() else repo_root / args.out).resolve()
            n = build_wiki_vault(repo_root, out_dir,
                                 extensions=args.extensions)
            print(f"✓ Wiki vault generated: {n} pages written to {out_dir}")
            print("  Open the directory in Obsidian to browse the graph.")
            return 0
        if sub == "sync":
            from codedna_tool.wiki import build_project_wiki
            repo_root = args.path.resolve()
            out_file = (args.out if args.out.is_absolute() else repo_root / args.out).resolve()
            build_project_wiki(repo_root, out_file)
            print(f"✓ Project wiki synced → {out_file}")
            print("  AGENT NOTES section preserved (if any).")
            return 0
        wiki_p.print_help()
        return 1

    if args.command == "check":
        target = args.path.resolve()
        if not target.exists():
            print(f"Error: {target} does not exist", file=sys.stderr)
            return 1
        repo_root = args.repo_root.resolve() if args.repo_root else None
        if not getattr(args, "extensions", None):
            exts = _auto_detect_extensions(target)
            print(f"Auto-detected: {', '.join(exts)}")
        else:
            exts = _normalize_extensions(args.extensions)
        merged_excludes = list(args.exclude) + _read_codedna_excludes(repo_root or target)
        return cmd_check(target, repo_root, merged_excludes, args.verbose, extensions=exts)

    # init / update share the same run() — only difference is force flag
    target = args.path.resolve()
    if not target.exists():
        print(f"Error: {target} does not exist", file=sys.stderr)
        return 1

    force = getattr(args, "force", False)  # update never forces
    repo_root = args.repo_root.resolve() if args.repo_root else None
    if repo_root is None and target.is_file():
        # Rules: one file has callers all over the project — a parent-only graph writes a false
        # `used_by: none`, which is worse than no header.
        from codedna_tool.audit import _project_root
        repo_root = _project_root(target)
    if not getattr(args, "extensions", None):
        exts = _auto_detect_extensions(target)
        print(f"Auto-detected: {', '.join(exts)}")
    else:
        exts = _normalize_extensions(args.extensions)

    merged_excludes = list(args.exclude) + _read_codedna_excludes(repo_root or target)
    run(
        target=target,
        levels=[1, 2],
        model=args.model,
        dry_run=args.dry_run,
        exclude=merged_excludes,
        force=force,
        no_llm=args.no_llm,
        only_public=not args.all_functions,
        verbose=args.verbose,
        api_key=args.api_key,
        repo_root=repo_root,
        extensions=exts,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
