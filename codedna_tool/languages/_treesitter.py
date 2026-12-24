"""_treesitter.py — Base class for tree-sitter-powered CodeDNA adapters.

exports: class TreeSitterAdapter
used_by: codedna_tool/languages/_ts_csharp.py → TreeSitterAdapter
         codedna_tool/languages/_ts_go.py → TreeSitterAdapter
         codedna_tool/languages/_ts_java.py → TreeSitterAdapter
         codedna_tool/languages/_ts_kotlin.py → TreeSitterAdapter
         codedna_tool/languages/_ts_php.py → TreeSitterAdapter
         codedna_tool/languages/_ts_ruby.py → TreeSitterAdapter
         codedna_tool/languages/_ts_rust.py → TreeSitterAdapter
         codedna_tool/languages/_ts_typescript.py → TreeSitterAdapter
rules:   tree-sitter is a core dependency for registered AST-backed source languages.
All adapters inherit inject_header() from the regex adapter; only extract_info() changes.
extract_info() must never raise — return LangFileInfo(parseable=False) on failure.
tree-sitter 0.25+ API: Query(lang, pattern) → QueryCursor(query) → cursor.captures(node).
_parse_cached() uses identity (is) check — callers must reuse the same bytes object
within a single extract_info() call to get cache hits; re-parse on different object.
agent:   claude-sonnet-4-6 | anthropic | 2026-04-16 | s_20260416_001 | extended used_by to all 6 new tree-sitter adapters (PHP, Java, Rust, C#, Ruby, Kotlin)
claude-sonnet-4-6 | anthropic | 2026-04-16 | s_20260416_002 | add _parse_cached() 1-entry cache — prevents parsing same bytes N times per extract_info() call
claude-sonnet-4-6 | anthropic | 2026-04-18 | s_20260418_php2 | GATE 3: delegate inject_function_rules() to regex_fallback — enables L2 PHPDoc Rules: via TreeSitterPhpAdapter
claude-sonnet-4-6 | anthropic | 2026-04-18 | s_20260418_ts | add _has_doc_block_above() + _fmt_sig() shared helpers — all 8 adapters use these for AST-based doc detection and full signature strings
gpt-5 | openai | 2026-08-20 | s_20260820_hardening | align dependency rule with pyproject and the registry's mandatory AST adapters
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_limits | an empty file read first no longer fails
"""

from __future__ import annotations


from tree_sitter import Language, Parser, Query, QueryCursor

from .base import LanguageAdapter


class TreeSitterAdapter(LanguageAdapter):
    """Base class for tree-sitter-powered language adapters.

    Rules:   Subclasses must set _language and _parser in __init__.
             extract_info() uses tree-sitter queries for accurate AST-based extraction.
             inject_header() is delegated to the regex adapter (same output format).
             tree-sitter 0.25+ uses QueryCursor for captures/matches, not Query directly.
    """

    _language: Language
    _parser: Parser

    def __init__(self, language: Language, regex_fallback: LanguageAdapter):
        self._language = language
        self._parser = Parser(language)
        self._regex_fallback = regex_fallback
        self._cached_src: bytes = b""
        self._cached_tree = None

    @property
    def comment_prefix(self) -> str:
        """Return the delegated adapter's comment prefix.

        Rules:   Header syntax remains owned by the language-specific structural adapter.
        """
        return self._regex_fallback.comment_prefix

    def inject_header(self, source: str, rel: str, exports: str, used_by: str,
                      rules: str, model_id: str, today: str) -> str:
        """Delegate language-specific header injection.

        Rules:   Do not implement header placement in the Tree-sitter layer.
        """
        return self._regex_fallback.inject_header(source, rel, exports, used_by, rules, model_id, today)

    def inject_function_rules(self, source: str, func, rules_text: str) -> str:
        """Delegate language-specific function annotation.

        Rules:   Function placement remains owned by the language-specific adapter.
        """
        return self._regex_fallback.inject_function_rules(source, func, rules_text)

    # ── Shared signature + doc helpers (used by all language adapters) ──────────

    @staticmethod
    def _has_doc_block_above(node) -> bool:
        """Return True if there is a doc comment immediately before this AST node.

        Rules:   Checks prev_named_sibling — must be a comment/doc node type.
                 Verified node types per language:
                   PHP:        ends with '*/' → from source lines (handled in _ts_php.py)
                   TypeScript: 'comment' starting with '/**'
                   Go:         'comment' (godoc: '//' line immediately before)
                   Java:       'block_comment' starting with '/**'
                   Rust:       'line_comment' with outer_doc_comment_marker child
                   C#:         'comment' starting with '///'
                   Ruby:       'comment' (any '#' line immediately before)
                   Kotlin:     'block_comment' starting with '/**'
                 Returns False when no prev_named_sibling exists.
        """
        prev = node.prev_named_sibling
        if prev is None:
            return False
        t = prev.text.decode("utf-8", errors="replace") if prev.text else ""
        node_type = prev.type
        if node_type == "block_comment":
            return t.lstrip().startswith("/**")
        if node_type == "comment":
            stripped = t.lstrip()
            return (stripped.startswith("/**") or stripped.startswith("//")
                    or stripped.startswith("#"))
        if node_type == "line_comment":
            # Rust: outer doc comment has a child 'outer_doc_comment_marker'
            return any(c.type == "outer_doc_comment_marker" for c in prev.children)
        return False

    @staticmethod
    def _fmt_sig(name: str, params_node, return_node) -> str:
        """Format a full function signature string from AST nodes.

        Rules:   name is the bare function/method name (e.g. 'Foo::bar').
                 params_node is the parameter list node (or None → bare name returned).
                 return_node is the return type node (or None → no return type appended).
                 Output: 'Foo::bar(TypeA $a, TypeB $b): ReturnType'
                 Keeps parameter text compact — strip internal whitespace to single space.
                 Returns bare name when params_node is None (safe fallback).
        """
        if params_node is None:
            return name
        params_text = params_node.text.decode("utf-8", errors="replace") if params_node.text else "()"
        # Normalize whitespace inside params: collapse multiple spaces/newlines
        import re as _re
        params_text = _re.sub(r"\s+", " ", params_text).strip()
        sig = f"{name}{params_text}"
        if return_node is not None:
            ret = return_node.text.decode("utf-8", errors="replace").strip()
            if ret:
                sig = f"{sig}: {ret}"
        return sig

    def _parse_cached(self, source_bytes: bytes):
        """Parse source_bytes, returning a cached tree when the same bytes object is reused.

        Rules:   Uses identity (is) not equality — zero-overhead for repeated calls within
                 a single extract_info() call where the same local variable is passed each time.
                 Cache is intentionally per-instance and NOT thread-safe (adapters are singletons).
        """
        # Rules: b"" is always the same object, so an empty file matches the initial value.
        if self._cached_tree is None or source_bytes is not self._cached_src:
            self._cached_tree = self._parser.parse(source_bytes)
            self._cached_src = source_bytes
        return self._cached_tree

    def _query_names(self, source_bytes: bytes, query_str: str, capture_name: str = "name") -> list[str]:
        """Run a tree-sitter query and return unique captured node texts."""
        tree = self._parse_cached(source_bytes)
        query = Query(self._language, query_str)
        cursor = QueryCursor(query)
        captures = cursor.captures(tree.root_node)
        nodes = captures.get(capture_name, [])
        seen: list[str] = []
        for node in nodes:
            text = node.text.decode("utf-8", errors="replace")
            if text not in seen:
                seen.append(text)
        return seen

    def _query_strings(self, source_bytes: bytes, query_str: str, capture_name: str = "source") -> list[str]:
        """Run a tree-sitter query and return unique captured strings (stripped of quotes)."""
        tree = self._parse_cached(source_bytes)
        query = Query(self._language, query_str)
        cursor = QueryCursor(query)
        captures = cursor.captures(tree.root_node)
        nodes = captures.get(capture_name, [])
        seen: list[str] = []
        for node in nodes:
            text = node.text.decode("utf-8", errors="replace").strip("'\"")
            if text not in seen:
                seen.append(text)
        return seen
