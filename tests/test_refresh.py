"""test_refresh.py — Tests for codedna refresh command and relative import resolution.

exports: PYTHON | run_codedna() | class TestRefresh | class TestRelativeImports | class TestReducedHeader | class TestCrossLanguageRefresh | class TestRefreshPreservesLLMAnnotations | class TestRefreshPreserveMatrix | class TestHasCodednaHeader | class TestRelatedField | class TestWikiField | class TestDocblockHeader | class TestLastCallerRemoved
used_by: none
rules:   Tests verify that refresh updates exports/used_by without touching rules/agent/message.
Tests also verify Python relative imports (from .module) are resolved correctly.
agent:   claude-opus-4-6 | anthropic | 2026-04-21 | s_20260421_wiki | add TestWikiField — 4 tests for the experimental wiki: pointer field (parse, rebuild, refresh preservation, opt-in absence)
claude-sonnet-4-6 | anthropic | 2026-04-22 | s_20260422_refresh | add TestRefreshPreservesLLMAnnotations — 3 regression tests for bug where refresh degraded real annotations to "none" on PHP config + Python files with no AST importers
claude-sonnet-4-6 | anthropic | 2026-04-22 | s_20260422_matrix | add TestRefreshPreserveMatrix — exhaustive 14-case matrix covering Python+PHP paths, all combinations of old/new exports/used_by values (preserve vs update vs no-change)
gpt-5 | openai | 2026-08-27 | s_20260827_header_parser | cover compact PHPDoc and JSDoc L1 headers whose inner lines omit leading stars
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_lastcaller | TestLastCallerRemoved: refresh and verify agree when no importer is left
message:
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

PYTHON = sys.executable


def _has_treesitter_php() -> bool:
    try:
        import tree_sitter_php  # noqa: F401
        return True
    except ImportError:
        return False


def run_codedna(*args, cwd=None):
    result = subprocess.run(
        [PYTHON, "-m", "codedna_tool.cli", *args],
        capture_output=True, text=True, cwd=cwd, timeout=60,
    )
    return result.returncode, result.stdout, result.stderr


class TestRefresh:
    def test_refresh_updates_used_by(self, tmp_path):
        """After adding a new importer, refresh should update used_by."""
        # Create and annotate initial project
        (tmp_path / "utils.py").write_text("def helper(): return 'ok'\n")
        (tmp_path / "app.py").write_text("from utils import helper\ndef main(): return helper()\n")
        run_codedna("init", str(tmp_path), "--no-llm")

        # Verify utils.py has used_by: app.py
        utils_content = (tmp_path / "utils.py").read_text()
        assert "app.py" in utils_content

        # Add a new file that imports utils
        (tmp_path / "worker.py").write_text("from utils import helper\ndef work(): return helper()\n")
        run_codedna("init", str(tmp_path), "--no-llm")  # annotate worker.py

        # Refresh should update utils.py used_by to include worker.py
        run_codedna("refresh", str(tmp_path))
        utils_content = (tmp_path / "utils.py").read_text()
        assert "worker.py" in utils_content

    def test_refresh_preserves_rules(self, tmp_path):
        """Refresh must NOT touch rules: field."""
        (tmp_path / "app.py").write_text(
            '"""app.py — test.\n\n'
            'exports: main() -> str\n'
            'used_by: none\n'
            'rules:   NEVER return None — always return empty string\n'
            'agent:   test | anthropic | 2026-04-15 | s_001 | initial\n'
            '"""\n\ndef main(): return ""\n'
        )
        run_codedna("refresh", str(tmp_path))
        content = (tmp_path / "app.py").read_text()
        assert "NEVER return None" in content

    def test_refresh_preserves_agent(self, tmp_path):
        """Refresh must NOT touch agent: field."""
        (tmp_path / "app.py").write_text(
            '"""app.py — test.\n\n'
            'exports: main() -> str\n'
            'used_by: none\n'
            'rules:   none\n'
            'agent:   my-special-model | anthropic | 2026-04-15 | s_001 | important note\n'
            '"""\n\ndef main(): return ""\n'
        )
        run_codedna("refresh", str(tmp_path))
        content = (tmp_path / "app.py").read_text()
        assert "my-special-model" in content
        assert "important note" in content

    def test_refresh_skips_unannotated(self, tmp_path):
        """Files without CodeDNA headers should be skipped."""
        (tmp_path / "bare.py").write_text("def foo(): pass\n")
        rc, out, err = run_codedna("refresh", str(tmp_path), "-v")
        assert "skip" in out.lower() or "skipped" in out.lower()

    def test_refresh_dry_run(self, tmp_path):
        """Dry run should not modify files."""
        (tmp_path / "app.py").write_text(
            '"""app.py — test.\n\nexports: old_function()\nused_by: none\nrules: none\n'
            'agent: test | 2026-04-15 | test\n"""\n\ndef new_function(): pass\n'
        )
        content_before = (tmp_path / "app.py").read_text()
        run_codedna("refresh", str(tmp_path), "--dry-run")
        content_after = (tmp_path / "app.py").read_text()
        assert content_before == content_after


class TestRelativeImports:
    def test_relative_import_resolves(self, tmp_path):
        """from .module import X should create used_by entry."""
        pkg = tmp_path / "mypkg"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("")
        (pkg / "base.py").write_text("class Base: pass\n")
        (pkg / "child.py").write_text("from .base import Base\nclass Child(Base): pass\n")

        run_codedna("init", str(tmp_path), "--no-llm")
        base_content = (pkg / "base.py").read_text()
        assert "child.py" in base_content

    def test_relative_import_parent(self, tmp_path):
        """from ..module import X should resolve to parent package."""
        pkg = tmp_path / "mypkg"
        sub = pkg / "sub"
        sub.mkdir(parents=True)
        (pkg / "__init__.py").write_text("")
        (sub / "__init__.py").write_text("")
        (pkg / "utils.py").write_text("def helper(): pass\n")
        (sub / "worker.py").write_text("from ..utils import helper\ndef work(): return helper()\n")

        run_codedna("init", str(tmp_path), "--no-llm")
        utils_content = (pkg / "utils.py").read_text()
        assert "worker.py" in utils_content or "sub" in utils_content


class TestReducedHeader:
    def test_non_python_has_full_header(self, tmp_path):
        """Non-Python files should get full header (exports + used_by + rules + agent)."""
        from codedna_tool.languages import get_adapter

        for ext, code in [
            (".ts", "export function hello() {}"),
            (".go", "package main\nfunc Hello() {}"),
            (".php", "<?php\nclass Foo {}"),
            (".java", "public class Foo {}"),
        ]:
            adapter = get_adapter(ext)
            result = adapter.inject_header(code, f"test{ext}", "Hello", "none", "none", "test", "2026-04-15")
            assert "exports:" in result, f"{ext} missing exports:"
            assert "used_by:" in result, f"{ext} missing used_by:"
            assert "rules:" in result, f"{ext} missing rules:"
            assert "agent:" in result, f"{ext} missing agent:"

    def test_python_has_full_header(self, tmp_path):
        """Python files must keep full header with exports and used_by."""
        run_codedna("init", str(tmp_path), "--no-llm")
        # Create a Python file and annotate
        (tmp_path / "app.py").write_text("def main(): pass\n")
        run_codedna("init", str(tmp_path), "--no-llm")
        content = (tmp_path / "app.py").read_text()
        assert "exports:" in content
        assert "used_by:" in content
        assert "rules:" in content

    def test_validator_accepts_full_php(self, tmp_path):
        """Validator should accept PHP with full header (exports + used_by + rules + agent)."""
        import sys
        sys.path.insert(0, str(Path(__file__).parent.parent / "tools"))
        import validate_manifests as vm
        p = tmp_path / "Foo.php"
        p.write_text(
            "<?php\n"
            "// Foo.php — test.\n"
            "//\n"
            "// exports: Foo\n"
            "// used_by: none\n"
            "// rules:   admin only\n"
            "// agent:   test | anthropic | 2026-04-16 | s_001 | test\n"
            "\nclass Foo {}\n"
        )
        r = vm.validate_file(p)
        assert r.valid, f"Full PHP header should pass: {r.errors}"

    def test_validator_rejects_python_without_exports(self, tmp_path):
        """Validator should reject Python with only rules + agent (missing exports/used_by)."""
        import sys
        sys.path.insert(0, str(Path(__file__).parent.parent / "tools"))
        import validate_manifests as vm
        p = tmp_path / "app.py"
        p.write_text('"""app.py — test.\n\nrules: none\nagent: test | 2026-04-15 | test\n"""\ndef foo(): pass\n')
        r = vm.validate_file(p)
        assert not r.valid, "Python without exports/used_by should fail"


class TestCrossLanguageRefresh:
    @pytest.mark.skipif(
        not _has_treesitter_php(),
        reason="tree-sitter-php not installed",
    )
    def test_refresh_php_used_by(self, tmp_path):
        """PHP file importing a class should populate used_by on the target."""
        # Create a mini PHP project with PSR-4 layout
        app = tmp_path / "app" / "Models"
        app.mkdir(parents=True)
        ctrl = tmp_path / "app" / "Http" / "Controllers"
        ctrl.mkdir(parents=True)

        # Model file
        (app / "User.php").write_text(
            "<?php\n"
            "// User.php — User model.\n//\n"
            "// exports: User\n"
            "// used_by: none\n"
            "// rules:   none\n"
            "// agent:   test | anthropic | 2026-04-18 | s_001 | test\n"
            "\nnamespace App\\Models;\n\nclass User {}\n"
        )

        # Controller that imports User
        (ctrl / "UserController.php").write_text(
            "<?php\n"
            "// UserController.php — handles users.\n//\n"
            "// exports: UserController\n"
            "// used_by: none\n"
            "// rules:   none\n"
            "// agent:   test | anthropic | 2026-04-18 | s_001 | test\n"
            "\nnamespace App\\Http\\Controllers;\n\n"
            "use App\\Models\\User;\n\n"
            "class UserController {\n"
            "    public function show() { return new User(); }\n"
            "}\n"
        )

        # Run refresh
        rc, out, err = run_codedna("refresh", str(tmp_path))
        assert rc == 0, f"refresh failed: {err}"

        # User.php should now have used_by mentioning UserController
        user_content = (app / "User.php").read_text()
        assert "UserController" in user_content or "Controllers" in user_content, \
            f"used_by not populated in User.php:\n{user_content}"

    @pytest.mark.skipif(
        not _has_treesitter_php(),
        reason="tree-sitter-php not installed",
    )
    def test_refresh_php_preserves_rules(self, tmp_path):
        """Refresh must preserve rules: and agent: in PHP headers."""
        (tmp_path / "Foo.php").write_text(
            "<?php\n"
            "// Foo.php — test.\n//\n"
            "// exports: Foo\n"
            "// used_by: none\n"
            "// rules:   NEVER delete — soft delete only\n"
            "// agent:   my-model | anthropic | 2026-04-18 | s_001 | important\n"
            "\nclass Foo {\n"
            "    public function bar() {}\n"
            "}\n"
        )
        rc, out, err = run_codedna("refresh", str(tmp_path))
        assert rc == 0
        content = (tmp_path / "Foo.php").read_text()
        assert "NEVER delete" in content, "rules: was modified"
        assert "my-model" in content, "agent: was modified"
        assert "important" in content, "agent narrative was modified"


class TestRefreshPreservesLLMAnnotations:
    """Regression tests for the bug where refresh degraded real annotations to 'none'.

    Root cause: tree-sitter/AST returning empty results (e.g. unresolved @/ aliases
    in TSX, or PHP config files with no structural importers) caused _fmt_exports /
    _fmt_used_by to emit "none", overwriting LLM-annotated values.

    Fix: if new value is "none" and old value is real, keep the old value.
    """

    def test_refresh_preserves_llm_exports_when_parser_finds_nothing(self, tmp_path):
        """If tree-sitter can't resolve exports, keep the existing LLM-annotated value."""
        (tmp_path / "config.php").write_text(
            "<?php\n"
            "// config.php — App configuration.\n//\n"
            "// exports: config array for app.name, app.env, app.debug\n"
            "// used_by: Laravel framework via config('app.*')\n"
            "// rules:   none\n"
            "// agent:   my-model | anthropic | 2026-04-22 | s_001 | LLM annotated\n"
            "\nreturn ['name' => 'App', 'env' => 'production'];\n"
        )
        rc, out, _ = run_codedna("refresh", str(tmp_path))
        assert rc == 0
        content = (tmp_path / "config.php").read_text()
        assert "config array for app.name" in content, \
            f"exports: was overwritten with 'none':\n{content}"
        assert "Laravel framework" in content, \
            f"used_by: was overwritten with 'none':\n{content}"

    def test_refresh_preserves_python_llm_exports_when_no_imports_found(self, tmp_path):
        """If AST finds no importers for a Python file, keep the existing used_by value."""
        (tmp_path / "constants.py").write_text(
            '"""constants.py — Shared constants.\n\n'
            'exports: MAX_RETRIES | TIMEOUT_SECONDS | DEFAULT_LOCALE\n'
            'used_by: services/billing.py → charge | services/email.py → send\n'
            'rules:   none\n'
            'agent:   my-model | anthropic | 2026-04-22 | s_001 | LLM annotated\n'
            '"""\n\n'
            'MAX_RETRIES = 3\nTIMEOUT_SECONDS = 30\nDEFAULT_LOCALE = "en"\n'
        )
        # No files import constants.py in this tmp dir — AST would compute used_by: none
        rc, out, _ = run_codedna("refresh", str(tmp_path))
        assert rc == 0
        content = (tmp_path / "constants.py").read_text()
        assert "services/billing.py" in content, \
            f"used_by: was overwritten with 'none':\n{content}"

    def test_refresh_still_updates_when_parser_finds_real_data(self, tmp_path):
        """When AST does find importers, used_by SHOULD be updated normally."""
        (tmp_path / "utils.py").write_text(
            '"""utils.py — Utilities.\n\n'
            'exports: helper()\n'
            'used_by: old_caller.py → old_fn\n'
            'rules:   none\n'
            'agent:   my-model | anthropic | 2026-04-22 | s_001 | test\n'
            '"""\n\ndef helper(): return "ok"\n'
        )
        (tmp_path / "app.py").write_text('from utils import helper\ndef main(): return helper()\n')
        rc, out, _ = run_codedna("refresh", str(tmp_path))
        assert rc == 0
        content = (tmp_path / "utils.py").read_text()
        assert "app.py" in content, "used_by was not updated when AST found a real importer"
        assert "old_caller.py" not in content, "stale used_by value was not replaced"


class TestRefreshPreserveMatrix:
    """Exhaustive matrix of preserve-vs-update behaviour in cmd_refresh.

    Axes:
      - file type: Python (AST path) vs non-Python/PHP (lang-header path)
      - old exports: real value | "none" | empty
      - old used_by: real value | "none" | empty
      - new exports computed by parser: real | "none" (parser blind)
      - new used_by computed by parser: real | "none" (no importers found)

    Expected outcome rule:
      - new=real, old=anything  → UPDATE (parser found evidence)
      - new="none", old=real    → PRESERVE (parser found nothing; trust LLM)
      - new="none", old="none"  → keep "none" (both agree — no update printed)
      - new="none", old=empty   → write "none" (no prior knowledge to protect)
    """

    # ── helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _py_file(exports: str, used_by: str) -> str:
        return (
            f'"""mod.py — Module.\n\n'
            f'exports: {exports}\n'
            f'used_by: {used_by}\n'
            f'rules:   none\n'
            f'agent:   test | anthropic | 2026-04-22 | s_001 | test\n'
            f'"""\n\ndef foo(): pass\n'
        )

    @staticmethod
    def _php_file(exports: str, used_by: str) -> str:
        return (
            "<?php\n"
            "// config.php — Config.\n//\n"
            f"// exports: {exports}\n"
            f"// used_by: {used_by}\n"
            "// rules:   none\n"
            "// agent:   test | anthropic | 2026-04-22 | s_001 | test\n"
            "\nreturn [];\n"
        )

    # ── Python path ───────────────────────────────────────────────────────────

    def test_py_preserve_exports_when_parser_blind(self, tmp_path):
        """Python: parser finds no public symbols → keep LLM exports value.

        Only private functions (underscore prefix) → AST returns [] → _fmt_exports="none".
        The fix must preserve the existing LLM-annotated value.
        """
        (tmp_path / "mod.py").write_text(
            '"""mod.py — Module.\n\n'
            'exports: MyClass | my_fn()\n'
            'used_by: caller.py → use_it\n'
            'rules:   none\n'
            'agent:   test | anthropic | 2026-04-22 | s_001 | test\n'
            '"""\n\n# intentionally no public symbols — simulates a config/constants module\n'
            'def _private_impl(): pass\n'
        )
        run_codedna("refresh", str(tmp_path))
        content = (tmp_path / "mod.py").read_text()
        assert "MyClass" in content, "exports: was zeroed out"

    def test_py_preserve_used_by_when_no_importers(self, tmp_path):
        """Python: no files import this module → keep LLM used_by."""
        (tmp_path / "mod.py").write_text(
            self._py_file("foo()", "external/app.py → boot")
        )
        run_codedna("refresh", str(tmp_path))
        content = (tmp_path / "mod.py").read_text()
        assert "external/app.py" in content, "used_by: was zeroed out"

    def test_py_update_used_by_when_importer_exists(self, tmp_path):
        """Python: real importer found → used_by IS updated."""
        (tmp_path / "mod.py").write_text(
            self._py_file("foo()", "stale_caller.py → old")
        )
        (tmp_path / "caller.py").write_text("from mod import foo\nfoo()\n")
        run_codedna("refresh", str(tmp_path))
        content = (tmp_path / "mod.py").read_text()
        assert "caller.py" in content, "used_by was not updated"
        assert "stale_caller.py" not in content, "stale value not removed"

    def test_py_update_exports_when_ast_finds_real(self, tmp_path):
        """Python: AST finds a public function → exports IS updated."""
        (tmp_path / "mod.py").write_text(
            self._py_file("none", "none")
        )
        # overwrite with a file that has a real public function
        (tmp_path / "mod.py").write_text(
            '"""mod.py — Module.\n\n'
            'exports: none\n'
            'used_by: none\n'
            'rules:   none\n'
            'agent:   test | anthropic | 2026-04-22 | s_001 | test\n'
            '"""\n\ndef my_real_function(): pass\n'
        )
        run_codedna("refresh", str(tmp_path))
        content = (tmp_path / "mod.py").read_text()
        assert "my_real_function" in content, "exports not updated from none→real"

    def test_py_both_none_old_both_none_no_change(self, tmp_path):
        """Python: old=none, parser=none → exports/used_by stay none.

        File with only private symbols → AST finds nothing → "none".
        Old value is already "none" → no update needed.
        """
        (tmp_path / "mod.py").write_text(
            '"""mod.py — Module.\n\n'
            'exports: none\n'
            'used_by: none\n'
            'rules:   none\n'
            'agent:   test | anthropic | 2026-04-22 | s_001 | test\n'
            '"""\n\ndef _internal(): pass\n'
        )
        run_codedna("refresh", str(tmp_path))
        content = (tmp_path / "mod.py").read_text()
        assert "exports: none" in content, "exports was unexpectedly changed"
        assert "used_by: none" in content, "used_by was unexpectedly changed"

    def test_py_preserve_only_exports_when_used_by_updated(self, tmp_path):
        """Python: exports parser-blind (no public symbols) but used_by found → preserve exports, update used_by."""
        (tmp_path / "mod.py").write_text(
            '"""mod.py — Module.\n\n'
            'exports: LLM annotated export list\n'
            'used_by: old_caller.py → fn\n'
            'rules:   none\n'
            'agent:   test | anthropic | 2026-04-22 | s_001 | test\n'
            '"""\n\ndef _internal(): pass\n'
        )
        (tmp_path / "real_caller.py").write_text("from mod import _internal\n")
        run_codedna("refresh", str(tmp_path))
        content = (tmp_path / "mod.py").read_text()
        assert "LLM annotated export list" in content, "exports was zeroed while used_by was updated"
        assert "real_caller.py" in content, "used_by was not updated"

    def test_py_preserve_rules_and_agent_always(self, tmp_path):
        """Python: rules: and agent: must never be touched by refresh."""
        (tmp_path / "mod.py").write_text(
            '"""mod.py — Module.\n\n'
            'exports: foo()\n'
            'used_by: none\n'
            'rules:   amount is cents not euros — divide by 100 before display\n'
            'agent:   my-model | anthropic | 2026-04-22 | s_001 | critical business rule here\n'
            '"""\n\ndef foo(): pass\n'
        )
        run_codedna("refresh", str(tmp_path))
        content = (tmp_path / "mod.py").read_text()
        assert "amount is cents not euros" in content, "rules: was modified"
        assert "critical business rule here" in content, "agent: was modified"

    # ── Non-Python / PHP path ─────────────────────────────────────────────────

    @pytest.mark.skipif(not _has_treesitter_php(), reason="tree-sitter-php not installed")
    def test_php_preserve_exports_when_parser_blind(self, tmp_path):
        """PHP: tree-sitter finds no exports → keep LLM value."""
        (tmp_path / "config.php").write_text(
            self._php_file("config array for app.name, app.env", "Laravel via config('app.*')")
        )
        run_codedna("refresh", str(tmp_path))
        content = (tmp_path / "config.php").read_text()
        assert "config array for app.name" in content, "exports: was overwritten"

    @pytest.mark.skipif(not _has_treesitter_php(), reason="tree-sitter-php not installed")
    def test_php_preserve_used_by_when_no_importers(self, tmp_path):
        """PHP: no PHP file imports this one in the tmp dir → keep LLM used_by."""
        (tmp_path / "config.php").write_text(
            self._php_file("config array", "external/app.php → bootstrap")
        )
        run_codedna("refresh", str(tmp_path))
        content = (tmp_path / "config.php").read_text()
        assert "external/app.php" in content, "used_by: was overwritten"

    @pytest.mark.skipif(not _has_treesitter_php(), reason="tree-sitter-php not installed")
    def test_php_update_used_by_when_importer_exists(self, tmp_path):
        """PHP: real importer found via Laravel PSR-4 layout → used_by IS updated.

        _resolve_use maps App\\Models\\User → app/Models/User.php (lowercase first segment).
        The files must mirror that layout for the resolver to find them.
        """
        model_dir = tmp_path / "app" / "Models"
        model_dir.mkdir(parents=True)
        ctrl_dir = tmp_path / "app" / "Http" / "Controllers"
        ctrl_dir.mkdir(parents=True)

        (model_dir / "User.php").write_text(
            "<?php\n"
            "// User.php — User model.\n//\n"
            "// exports: User\n"
            "// used_by: stale.php → old\n"
            "// rules:   none\n"
            "// agent:   test | anthropic | 2026-04-22 | s_001 | test\n"
            "\nnamespace App\\Models;\nclass User {}\n"
        )
        (ctrl_dir / "UserController.php").write_text(
            "<?php\n"
            "namespace App\\Http\\Controllers;\n"
            "use App\\Models\\User;\n"
            "class UserController { public function show() { return new User(); } }\n"
        )
        run_codedna("refresh", str(tmp_path))
        content = (model_dir / "User.php").read_text()
        assert "UserController" in content or "Controllers" in content, "used_by not updated"
        assert "stale.php" not in content, "stale value not removed"

    @pytest.mark.skipif(not _has_treesitter_php(), reason="tree-sitter-php not installed")
    def test_php_none_to_none_no_change(self, tmp_path):
        """PHP: old=none, parser=none → file unchanged."""
        source = self._php_file("none", "none")
        (tmp_path / "config.php").write_text(source)
        run_codedna("refresh", str(tmp_path))
        content = (tmp_path / "config.php").read_text()
        assert content == source, "file was modified when nothing changed"

    @pytest.mark.skipif(not _has_treesitter_php(), reason="tree-sitter-php not installed")
    def test_php_preserve_rules_and_agent_always(self, tmp_path):
        """PHP: rules: and agent: must never be touched by refresh."""
        (tmp_path / "Foo.php").write_text(
            "<?php\n"
            "// Foo.php — Foo.\n//\n"
            "// exports: Foo\n"
            "// used_by: none\n"
            "// rules:   soft-delete only — NEVER use DELETE\n"
            "// agent:   my-model | anthropic | 2026-04-22 | s_001 | critical\n"
            "\nclass Foo {}\n"
        )
        run_codedna("refresh", str(tmp_path))
        content = (tmp_path / "Foo.php").read_text()
        assert "soft-delete only" in content, "rules: was modified"
        assert "critical" in content, "agent: was modified"


class TestHasCodednaHeader:
    def test_detects_reduced_header(self):
        """has_codedna_header should detect headers with only rules:/agent: (no exports)."""
        from codedna_tool.languages.go import GoAdapter
        adapter = GoAdapter()

        reduced = "// main.go — entry.\n//\n// rules: none\n// agent: test | 2026-04-15 | test\n\npackage main\n"
        assert adapter.has_codedna_header(reduced)

    def test_detects_full_header(self):
        from codedna_tool.languages.go import GoAdapter
        adapter = GoAdapter()

        full = "// main.go — entry.\n//\n// exports: Main\n// used_by: none\n// rules: none\n// agent: test\n\npackage main\n"
        assert adapter.has_codedna_header(full)

    def test_detects_no_header(self):
        from codedna_tool.languages.go import GoAdapter
        adapter = GoAdapter()

        bare = "package main\n\nfunc Main() {}\n"
        assert not adapter.has_codedna_header(bare)


class TestRelatedField:
    """Tests for the related: field (v0.9) — semantic cross-cutting links."""

    def test_parser_recognizes_related(self):
        from codedna_tool.cli import _parse_existing_docstring

        doc = '"""test.py — test.\n\nexports: foo()\nused_by: bar.py → baz\nrelated: other.py — shares logic\nrules:   none\nagent:   test | anthropic | 2026-04-20 | s_001 | test\n"""'
        fields = _parse_existing_docstring(doc)
        assert "related" in fields
        assert "shares logic" in fields["related"]

    def test_rebuild_preserves_related(self):
        from codedna_tool.cli import _parse_existing_docstring, _rebuild_docstring

        doc = '"""test.py — test.\n\nexports: foo()\nused_by: bar.py → baz\nrelated: other.py — shares logic\n         another.py — same pattern\nrules:   none\nagent:   test | anthropic | 2026-04-20 | s_001 | test\n"""'
        fields = _parse_existing_docstring(doc)
        rebuilt = _rebuild_docstring(fields, "new_foo()", "new_bar.py → new_baz")
        assert "related:" in rebuilt
        assert "shares logic" in rebuilt
        assert "same pattern" in rebuilt

    def test_rebuild_preserves_prose_body(self):
        """Issue #10 for refresh: hand-written prose between the summary line
        and the first field must survive a refresh, not just an init --force."""
        from codedna_tool.cli import _parse_existing_docstring, _rebuild_docstring

        doc = (
            "test.py — DNS adapter interface.\n"
            "\n"
            "Every provider adapter implements `DnsAdapter` so skills can\n"
            "treat DNS as a provider-neutral surface.\n"
            "\n"
            "  indented note with a backslash \\\\n kept verbatim\n"
            "\n"
            "exports: foo()\n"
            "used_by: bar.py → baz\n"
            "rules:   none\n"
            "agent:   test | anthropic | 2026-04-20 | s_001 | test\n"
            "message: \n"
        )
        fields = _parse_existing_docstring(doc)
        assert fields["body"].startswith("Every provider adapter")
        assert "  indented note with a backslash \\\\n kept verbatim" in fields["body"]
        rebuilt = _rebuild_docstring(fields, "new_foo()", "new_bar.py → new_baz")
        assert "treat DNS as a provider-neutral surface." in rebuilt
        assert "  indented note with a backslash \\\\n kept verbatim" in rebuilt
        assert rebuilt.index("provider-neutral") < rebuilt.index("exports: new_foo()")
        # Round-trip is stable: a second parse/rebuild yields identical text.
        again = _rebuild_docstring(_parse_existing_docstring(rebuilt[3:-5]), "new_foo()", "new_bar.py → new_baz")
        assert again == rebuilt

    def test_refresh_preserves_related(self, tmp_path):
        """codedna refresh must not strip related: when updating used_by."""
        (tmp_path / "utils.py").write_text(
            '"""utils.py — utils.\n\n'
            'exports: helper()\n'
            'used_by: none\n'
            'related: other.py — shares algorithm\n'
            'rules:   none\n'
            'agent:   test | anthropic | 2026-04-20 | s_001 | test\n'
            '"""\n\ndef helper(): return "ok"\n'
        )
        (tmp_path / "app.py").write_text('from utils import helper\ndef main(): return helper()\n')
        run_codedna("init", str(tmp_path), "--no-llm")
        run_codedna("refresh", str(tmp_path))

        utils = (tmp_path / "utils.py").read_text()
        assert "related: other.py — shares algorithm" in utils
        assert "app.py" in utils  # used_by was updated

    def test_has_codedna_header_detects_related_only(self):
        from codedna_tool.languages.go import GoAdapter
        adapter = GoAdapter()

        src = "// main.go — entry.\n//\n// related: other.go — shares logic\n\npackage main\n"
        assert adapter.has_codedna_header(src)


class TestWikiField:
    """Tests for the wiki: field (experimental v0.9) — Karpathy LLM-wiki pointer."""

    def test_parser_recognizes_wiki(self):
        from codedna_tool.cli import _parse_existing_docstring

        doc = (
            '"""test.py — test.\n\n'
            'exports: foo()\n'
            'used_by: bar.py → baz\n'
            'wiki:    docs/wiki/test.md\n'
            'rules:   none\n'
            'agent:   test | anthropic | 2026-04-21 | s_001 | test\n'
            '"""'
        )
        fields = _parse_existing_docstring(doc)
        assert "wiki" in fields
        assert "docs/wiki/test.md" in fields["wiki"]

    def test_rebuild_preserves_wiki(self):
        from codedna_tool.cli import _parse_existing_docstring, _rebuild_docstring

        doc = (
            '"""test.py — test.\n\n'
            'exports: foo()\n'
            'used_by: bar.py → baz\n'
            'related: other.py — shares logic\n'
            'wiki:    docs/wiki/test.md\n'
            'rules:   none\n'
            'agent:   test | anthropic | 2026-04-21 | s_001 | test\n'
            '"""'
        )
        fields = _parse_existing_docstring(doc)
        rebuilt = _rebuild_docstring(fields, "new_foo()", "new_bar.py → new_baz")
        assert "wiki:" in rebuilt
        assert "docs/wiki/test.md" in rebuilt
        # Order check: wiki must come after related, before rules
        assert rebuilt.index("related:") < rebuilt.index("wiki:") < rebuilt.index("rules:")

    def test_refresh_preserves_wiki(self, tmp_path):
        """codedna refresh must not strip wiki: when updating used_by."""
        (tmp_path / "utils.py").write_text(
            '"""utils.py — utils.\n\n'
            'exports: helper()\n'
            'used_by: none\n'
            'wiki:    docs/wiki/utils.md\n'
            'rules:   none\n'
            'agent:   test | anthropic | 2026-04-21 | s_001 | test\n'
            '"""\n\ndef helper(): return "ok"\n'
        )
        (tmp_path / "app.py").write_text('from utils import helper\ndef main(): return helper()\n')
        run_codedna("init", str(tmp_path), "--no-llm")
        run_codedna("refresh", str(tmp_path))

        utils = (tmp_path / "utils.py").read_text()
        assert "wiki:    docs/wiki/utils.md" in utils
        assert "app.py" in utils  # used_by was updated

    def test_wiki_is_optional(self):
        """Missing wiki: must never trigger an error — it's opt-in."""
        from codedna_tool.cli import _parse_existing_docstring

        doc = (
            '"""test.py — test.\n\n'
            'exports: foo()\n'
            'used_by: none\n'
            'rules:   none\n'
            'agent:   test | anthropic | 2026-04-21 | s_001 | test\n'
            '"""'
        )
        fields = _parse_existing_docstring(doc)
        assert "wiki" not in fields  # absent, not empty


class TestDocblockHeader:
    """Tests for /** */ JSDoc/PHPDoc-style CodeDNA headers (Vibe Bridge report).

    Some agents/tools emit the CodeDNA header inside a docblock where each line
    starts with '*' instead of the single-line // that inject_header writes.
    _parse_lang_header must accept both so refresh and wiki bootstrap don't
    silently skip docblock-annotated PHP/TSX files.
    """

    _DOCBLOCK = (
        "<?php\n"
        "/**\n"
        " * UserService.php — user domain logic.\n"
        " *\n"
        " * exports: UserService::create | UserService::find\n"
        " * used_by: app/Http/Controllers/UserController.php → store\n"
        " * rules:   amounts in cents — divide by 100 before display\n"
        " * agent:   deepseek-v4-pro | deepseek | 2026-07-10 | s_x | init\n"
        " */\n"
        "class UserService {}\n"
    )

    def test_parses_docblock_fields(self):
        from codedna_tool.cli import _parse_lang_header
        fields = _parse_lang_header(self._DOCBLOCK, "//")
        assert fields is not None
        assert "UserService::create" in fields["exports"]
        assert "UserController.php" in fields["used_by"]
        assert "cents" in fields["rules"]

    def test_docblock_header_range_covers_block(self):
        """Header range must include the /** opener and */ closer for clean replace."""
        from codedna_tool.cli import _parse_lang_header
        fields = _parse_lang_header(self._DOCBLOCK, "//")
        # /** is line index 1, */ is line index 8
        assert int(fields["_header_start"]) == 1
        assert int(fields["_header_end"]) == 8

    def test_docblock_replace_roundtrip(self):
        from codedna_tool.cli import (
            _parse_lang_header, _rebuild_lang_header, _replace_lang_header,
        )
        fields = _parse_lang_header(self._DOCBLOCK, "//")
        new_header = _rebuild_lang_header(fields, "NEW::m", "app/Foo.php → bar", "//")
        out = _replace_lang_header(self._DOCBLOCK, fields, new_header)
        assert "class UserService {}" in out  # body preserved
        assert "NEW::m" in out
        assert "app/Foo.php → bar" in out

    def test_single_line_header_still_parses(self):
        """Regression: the classic // header must keep working."""
        from codedna_tool.cli import _parse_lang_header
        src = (
            "<?php\n"
            "// UserService.php — user logic.\n"
            "//\n"
            "// exports: UserService::create\n"
            "// used_by: none\n"
            "// rules:   none\n"
            "// agent:   x | y | z | s | init\n"
            "class UserService {}\n"
        )
        fields = _parse_lang_header(src, "//")
        assert fields is not None
        assert "UserService::create" in fields["exports"]

    def test_no_header_returns_none(self):
        from codedna_tool.cli import _parse_lang_header
        assert _parse_lang_header("<?php\nclass Foo {}\n", "//") is None

    def test_single_line_jsdoc_does_not_open_block(self):
        """Regression: `/** foo */` on one line must not leave the parser in
        block mode. Before the fix, every later code line was read as comment
        content, a template literal containing " — " became first_line,
        `agent: o.agent,` became the agent field, and refresh replaced the
        whole phantom range — deleting real code."""
        from codedna_tool.cli import _parse_lang_header
        from codedna_tool.languages import get_adapter
        src = (
            "import { x } from './x.js';\n"
            "\n"
            "/** Map the band to a priority. */\n"
            "function band(b: string): string { return b; }\n"
            "\n"
            "function line(o: any): string {\n"
            "  return `- **${o.title}** — _${o.severity}_`;\n"
            "}\n"
            "export function render(o: any) {\n"
            "  return {\n"
            "    agent: o.agent,\n"
            "    rules: o.rules,\n"
            "  };\n"
            "}\n"
        )
        assert _parse_lang_header(src, "//") is None
        assert get_adapter(".ts").has_codedna_header(src) is False

        annotated = get_adapter(".ts").inject_header(
            src, "render.ts", "render", "none", "none", "test", "2026-09-03")
        fields = _parse_lang_header(annotated, "//")
        assert fields is not None
        assert "render" in fields["exports"]
        # Header range stops at the header — never reaches the code below.
        assert int(fields["_header_end"]) < annotated.splitlines().index("/** Map the band to a priority. */")

    def test_compact_phpdoc_without_star_prefixes(self):
        """The exact Laravel format from the 1.2.0 parser regression is valid."""
        from codedna_tool.cli import _parse_lang_header
        source = """<?php

/**TriggerDeploy.php — Triggera il deploy Plesk via webhook Git in loopback.

exports: handle(Request) -> string
used_by: app/Ai/Agents/DeployAgent.php → tools
rules:   chiama il webhook Plesk in loopback 127.0.0.1:8443
agent:   test | openai | 2026-08-27 | s_test | regression
*/
"""
        fields = _parse_lang_header(source, "//")
        assert fields is not None
        assert "handle(Request)" in fields["exports"]
        assert int(fields["_header_start"]) == 2
        assert int(fields["_header_end"]) == 8

    def test_compact_jsdoc_without_star_prefixes(self):
        """JSX compact block comments share the canonical parser."""
        from codedna_tool.cli import _parse_lang_header
        source = """/*ToolActivityGroup.jsx — Renders compact execution activity.

exports: ToolActivityGroup, ContextCompactionActivity
used_by: resources/js/AdminPanel.jsx
rules:   collapsed summary remains one accessible button
agent:   test | openai | 2026-08-27 | s_test | regression
*/
"""
        fields = _parse_lang_header(source, "//")
        assert fields is not None
        assert "ContextCompactionActivity" in fields["exports"]


class TestLastCallerRemoved:
    """A file whose last caller is gone: refresh writes none, and verify agrees with refresh."""

    HEADER = "exports: price\nused_by: {}\nrules:   none\nagent:   t | t | 2026-01-01 | s | t\n"

    def _project(self, tmp_path, used_by, caller):
        (tmp_path / "billing.py").write_text(
            f'"""billing.py — Prices.\n\n{self.HEADER.format(used_by)}"""\n\ndef price():\n    return 1\n')
        (tmp_path / "shop.py").write_text(
            f'"""shop.py — Shop.\n\nexports: none\nused_by: none\nrules:   none\nagent:   t\n"""\n{caller}\n')

    def _refresh(self, tmp_path):
        from codedna_tool.audit import verify_repository

        before = verify_repository(tmp_path)
        assert run_codedna("refresh", str(tmp_path))[0] == 0
        return before, verify_repository(tmp_path), (tmp_path / "billing.py").read_text()

    def test_caller_that_stopped_importing_is_removed(self, tmp_path):
        self._project(tmp_path, "shop.py → price", "_x = 1")
        before, after, text = self._refresh(tmp_path)
        assert [issue["code"] for issue in before["issues"]] == ["used_by_drift"]
        assert "used_by: none" in text and after["issues"] == []

    def test_non_python_caller_is_removed(self, tmp_path):
        head = "// {0} — X.\n//\n// exports: {1}\n// used_by: {2}\n// rules:   none\n// agent:   t\n\n"
        (tmp_path / "money.ts").write_text(head.format("money.ts", "price", "shop.ts") + "export function price() {}\n")
        (tmp_path / "shop.ts").write_text(head.format("shop.ts", "none", "none") + "const x = 1;\n")
        assert run_codedna("refresh", str(tmp_path))[0] == 0
        assert "// used_by: none" in (tmp_path / "money.ts").read_text()

    def test_deleted_caller_is_removed(self, tmp_path):
        import subprocess

        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=tmp_path, check=True,
                           capture_output=True)

        self._project(tmp_path, "shop.py → price", "from billing import price")
        git("init", "-q")
        git("add", "-A")
        git("commit", "-qm", "x")
        (tmp_path / "shop.py").unlink()
        _before, after, text = self._refresh(tmp_path)
        assert "used_by: none" in text and after["issues"] == []

    def test_callers_the_sources_cannot_disprove_stay_as_warning(self, tmp_path):
        self._project(tmp_path, "shop.py → price\n         external/app.py → boot\n         cron job, nightly",
                      "_handler = 'billing.price'")
        _before, after, text = self._refresh(tmp_path)
        assert all(item in text for item in ("shop.py → price", "external/app.py → boot", "cron job, nightly"))
        assert after["ok"] and [issue["code"] for issue in after["issues"]] == ["used_by_unproven"]

    def test_note_after_none_is_kept(self, tmp_path):
        self._project(tmp_path, "none (entry-point script)", "_x = 1")
        _before, after, text = self._refresh(tmp_path)
        assert "used_by: none (entry-point script)" in text and after["issues"] == []
