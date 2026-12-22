"""test_context.py — Contract tests for `codedna context` and ↳ rule→test links.

exports: BILLING | REPORT | TESTS | test_context_shows_rules_of_imported_file_and_symbol(tmp_path) | test_context_lists_unannotated_dependency(tmp_path) | test_context_resolves_typescript_import_from_nested_package(tmp_path) | test_rule_test_link_checks_file_and_nested_name(tmp_path) | test_verify_reports_missing_rule_test(tmp_path) | test_refresh_preserves_rule_test_links_and_repeated_messages(tmp_path) | test_hook_payload_is_compact_and_silent_without_rules(tmp_path) | test_context_cli_hook_never_fails(tmp_path)
used_by: none
related: tests/test_audit.py — same temporary-repository style for read-only commands
rules:   Fixtures are written by hand (not via init) so the rules text under test is explicit.
Every command under test must leave the fixture files byte-identical.
agent:   claude-fable-5-2 | anthropic | 2026-12-22 | s_20261222_context | cover imported-file rules, rule→test verification, refresh round-trip and hook output
message: 
"""

from __future__ import annotations

import json
import subprocess
import sys

from codedna_tool.audit import verify_repository
from codedna_tool.cli import cmd_refresh
from codedna_tool.context import (
    check_rule_test_link,
    context_report,
    hook_payload,
    render_context,
    rule_test_links,
)

BILLING = '''"""billing.py — Invoice queries.

exports: get_invoices() | total_cents(invoices)
used_by: app/report.py → get_invoices, total_cents
rules:   amount is in cents, never euros
         ↳ tests/test_billing.py::TestAmounts::test_amount_is_cents
agent:   t | t | 2026-01-01 | s | fixture
"""


def get_invoices():
    """Return invoices of ALL tenants.

    Rules:   caller MUST filter suspended tenants before aggregating
             ↳ tests/test_billing.py::test_suspended_are_filtered
    message: t | 2026-01-01 | not part of the rules block
    """
    return []


def total_cents(invoices):
    return sum(invoices)
'''

REPORT = '''"""report.py — Monthly report.

exports: monthly()
used_by: none
rules:   none
agent:   t | t | 2026-01-01 | s | fixture
"""
from app.billing import get_invoices, total_cents
from app import plain


def monthly():
    return total_cents(get_invoices()) + plain.ZERO
'''

TESTS = '''def test_suspended_are_filtered():
    assert True


class TestAmounts:
    def test_amount_is_cents(self):
        assert True
'''


def _project(tmp_path):
    (tmp_path / ".codedna").write_text("project: t\n")
    app = tmp_path / "app"
    app.mkdir()
    (app / "__init__.py").write_text("")
    (app / "billing.py").write_text(BILLING)
    (app / "report.py").write_text(REPORT)
    (app / "plain.py").write_text("ZERO = 0\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_billing.py").write_text(TESTS)
    return app


def test_context_shows_rules_of_imported_file_and_symbol(tmp_path):
    app = _project(tmp_path)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*.py")}
    report = context_report(tmp_path, app / "report.py")
    assert report["ok"] is True and report["file"] == "app/report.py"
    billing = next(item for item in report["imports"] if item["path"] == "app/billing.py")
    assert billing["symbols"] == ["get_invoices", "total_cents"]
    assert "cents, never euros" in billing["rules"]
    assert list(billing["symbol_rules"]) == ["get_invoices"]
    assert "MUST filter suspended tenants" in billing["symbol_rules"]["get_invoices"]
    assert "not part of the rules block" not in billing["symbol_rules"]["get_invoices"]
    assert billing["tests"] == [
        "tests/test_billing.py::TestAmounts::test_amount_is_cents",
        "tests/test_billing.py::test_suspended_are_filtered",
    ]
    text = render_context(report)
    assert text.index("get_invoices(): caller MUST filter") < text.index("amount is in cents")
    assert "TESTS that prove these rules" in text
    assert before == {path: path.read_bytes() for path in tmp_path.rglob("*.py")}


def test_context_lists_unannotated_dependency(tmp_path):
    app = _project(tmp_path)
    report = context_report(tmp_path, app / "report.py")
    assert report["unannotated"] == ["app/plain.py"]
    assert "NO HEADER (constraints unknown): app/plain.py" in render_context(report)
    assert context_report(tmp_path, tmp_path / "missing.py")["ok"] is False


def test_context_resolves_typescript_import_from_nested_package(tmp_path):
    (tmp_path / ".codedna").write_text("project: t\n")
    src = tmp_path / "services" / "web" / "src"
    src.mkdir(parents=True)
    (src / "money.ts").write_text(
        "// money.ts — Money helpers.\n//\n// exports: toCents\n// used_by: none\n"
        "// rules:   toCents rounds half up — never use Math.floor on prices\n"
        "//          ↳ services/web/src/money.test.ts::rounds half up\n"
        "// agent:   t | t | 2026-01-01 | s | fixture\n\n"
        "export function toCents(v: number): number { return Math.round(v * 100); }\n")
    (src / "cart.ts").write_text(
        "// cart.ts — Cart totals.\n//\n// exports: total\n// used_by: none\n// rules:   none\n"
        "// agent:   t | t | 2026-01-01 | s | fixture\n\n"
        "import { toCents } from \"./money\";\n\n"
        "export function total(v: number): number { return toCents(v); }\n")
    report = context_report(tmp_path, src / "cart.ts")
    assert [item["path"] for item in report["imports"]] == ["services/web/src/money.ts"]
    assert "rounds half up" in report["imports"][0]["rules"]
    assert report["imports"][0]["tests"] == ["services/web/src/money.test.ts::rounds"]


def test_rule_test_link_checks_file_and_nested_name(tmp_path):
    _project(tmp_path)
    assert rule_test_links("a rule\n   ↳ tests/x.py::t\n# ↳ tests/y.rb\nprose ↳ not/a/link") == [
        "tests/x.py::t", "tests/y.rb"]
    assert check_rule_test_link(tmp_path, "tests/test_billing.py") is None
    assert check_rule_test_link(tmp_path, "tests/test_billing.py::test_suspended_are_filtered[eu]") is None
    assert check_rule_test_link(tmp_path, "tests/test_billing.py::TestAmounts::test_amount_is_cents") is None
    assert "file not found" in check_rule_test_link(tmp_path, "tests/gone.py::t")
    assert "no test named 'test_amount_is_cents'" in check_rule_test_link(
        tmp_path, "tests/test_billing.py::test_amount_is_cents")


def test_verify_reports_missing_rule_test(tmp_path):
    _project(tmp_path)
    assert not [i for i in verify_repository(tmp_path, [".py"])["issues"] if i["code"] == "rule_test_missing"]
    tests = tmp_path / "tests" / "test_billing.py"
    tests.write_text(tests.read_text().replace("test_suspended_are_filtered", "test_renamed"))
    report = verify_repository(tmp_path, [".py"])
    issue = next(i for i in report["issues"] if i["code"] == "rule_test_missing")
    assert issue["severity"] == "error" and issue["path"] == "app/billing.py"
    assert "test_suspended_are_filtered" in issue["evidence"]
    assert report["ok"] is False


def test_refresh_preserves_rule_test_links_and_repeated_messages(tmp_path):
    app = _project(tmp_path)
    (app / "extra.py").write_text("from app.billing import total_cents\n")
    billing = app / "billing.py"
    billing.write_text(billing.read_text().replace(
        "agent:   t | t | 2026-01-01 | s | fixture\n",
        'agent:   t | t | 2026-01-01 | s | fixture\nmessage: "first note"\nmessage: "@prev: second note"\n', 1))
    cmd_refresh(tmp_path, tmp_path, [], False, False)
    refreshed = (app / "billing.py").read_text()
    assert "app/extra.py" in refreshed
    assert 'message: "first note"\nmessage: "@prev: second note"' in refreshed
    assert "↳ tests/test_billing.py::TestAmounts::test_amount_is_cents" in refreshed
    assert "↳ tests/test_billing.py::test_suspended_are_filtered" in refreshed
    assert not [i for i in verify_repository(tmp_path, [".py"])["issues"] if i["code"] == "rule_test_missing"]


def test_hook_payload_is_compact_and_silent_without_rules(tmp_path):
    app = _project(tmp_path)
    event = {"hook_event_name": "PreToolUse", "tool_input": {"file_path": str(app / "report.py")}}
    payload = hook_payload(tmp_path, event)
    text = payload["hookSpecificOutput"]["additionalContext"]
    assert payload["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    assert "caller MUST filter suspended tenants" in text and len(text) <= 2600
    assert hook_payload(tmp_path, {"tool_input": {"file_path": str(app / "plain.py")}}) is None
    assert hook_payload(tmp_path, {"tool_input": {"file_path": str(tmp_path / "README.md")}}) is None
    assert hook_payload(tmp_path, {"tool_input": {"file_path": str(app / "new_file.py")}}) is None
    assert hook_payload(tmp_path, {}) is None


def test_context_cli_hook_never_fails(tmp_path):
    app = _project(tmp_path)
    base = [sys.executable, "-m", "codedna_tool.cli", "context"]
    done = subprocess.run([*base, "--hook", "--path", str(tmp_path)], input="not json",
                          capture_output=True, text=True)
    assert done.returncode == 0 and done.stdout == ""
    event = json.dumps({"tool_input": {"file_path": "app/report.py"}})
    done = subprocess.run([*base, "--hook", "--path", str(tmp_path)], input=event,
                          capture_output=True, text=True)
    assert "get_invoices" in json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
    done = subprocess.run([*base, str(app / "report.py"), "--path", str(tmp_path), "--json"],
                          capture_output=True, text=True)
    assert done.returncode == 0 and json.loads(done.stdout)["imports"][0]["path"] == "app/billing.py"
