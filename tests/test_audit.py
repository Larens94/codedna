"""test_audit.py — Contract tests for verify, impact, and doctor commands.

exports: test_verify_clean_project_is_ok_and_read_only(tmp_path) | test_verify_reports_export_drift_with_evidence(tmp_path) | test_verify_reports_used_by_drift(tmp_path) | test_verify_subdirectory_honours_repository_excludes(tmp_path) | test_impact_finds_transitive_dependants_and_rules(tmp_path) | test_impact_unknown_query_is_not_ok(tmp_path) | test_doctor_distinguishes_errors_and_optional_warnings(tmp_path) | test_verify_cli_json_has_stable_exit_contract(tmp_path) | test_impact_cli_unknown_query_exits_one(tmp_path) | test_changed_scope_hides_legacy_drift_but_reports_new_drift(tmp_path) | test_changed_scope_reports_stale_caller_in_unchanged_file(tmp_path) | test_review_rules_warns_only_when_body_outruns_header(tmp_path) | test_review_rules_without_git_degrades_to_warning(tmp_path) | test_verify_cli_changed_and_review_flags(tmp_path) | test_verify_is_clean_right_after_init(tmp_path) | test_installed_text_never_suggests_foreign_pypi_package()
used_by: none
related: tests/test_cli.py — subprocess CLI contract coverage
rules:   Audit tests operate only on temporary repositories and assert read-only behavior.
Git-backed tests must commit with explicit GIT_COMMITTER_DATE: blame compares committer
times at one-second resolution, so same-second commits would make them flaky.
agent:   gpt-5 | openai | 2026-08-20 | s_20260820_audit | add evidence, traversal, health, and no-write command tests
claude-fable-5-2 | anthropic | 2026-12-18 | s_20261218_scope | cover verify changed-file scoping and the rules_review warning contract
claude-opus-5-6 | anthropic | 2026-12-22 | s_20261222_firstrun | cover first-run verify on shapes that failed on Flask, Django and gin
message:
"""

from __future__ import annotations

import json
import subprocess
import sys

from codedna_tool.audit import doctor_report, impact_report, verify_repository
from codedna_tool.cli import run


def _annotated_project(tmp_path):
    package = tmp_path / "app"
    package.mkdir()
    (package / "service.py").write_text("def create_user():\n    return 1\n")
    (package / "api.py").write_text("from app.service import create_user\n\ndef route():\n    return create_user()\n")
    run(tmp_path, [1, 2], "test", False, [], False, True, True, False, None,
        repo_root=tmp_path, extensions=[".py"])
    return package


def test_verify_clean_project_is_ok_and_read_only(tmp_path):
    _annotated_project(tmp_path)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*.py")}
    report = verify_repository(tmp_path, [".py"])
    assert report["ok"] is True
    assert report["issues"] == []
    assert before == {path: path.read_bytes() for path in tmp_path.rglob("*.py")}


def test_verify_reports_export_drift_with_evidence(tmp_path):
    package = _annotated_project(tmp_path)
    path = package / "service.py"
    path.write_text(path.read_text().replace("create_user", "register_user", 1))
    report = verify_repository(tmp_path, [".py"])
    issue = next(item for item in report["issues"] if item["code"] == "export_drift")
    assert issue["path"] == "app/service.py"
    assert "create_user" in issue["evidence"]
    assert "register_user" in issue["evidence"]


def test_verify_reports_used_by_drift(tmp_path):
    package = _annotated_project(tmp_path)
    api = package / "api.py"
    api.write_text(api.read_text().replace("from app.service import create_user\n", ""))
    report = verify_repository(tmp_path, [".py"])
    assert any(item["code"] == "used_by_drift" and item["path"] == "app/service.py"
               for item in report["issues"])


def test_verify_subdirectory_honours_repository_excludes(tmp_path):
    package = _annotated_project(tmp_path)
    generated = tmp_path / "generated"
    generated.mkdir()
    (generated / "caller.py").write_text("from app.service import create_user\n")
    (tmp_path / ".codedna").write_text(
        'project: demo\nexclude:\n  - "generated/**"\nagent_sessions: []\n'
    )
    report = verify_repository(package, [".py"])
    assert report["ok"] is True


def test_impact_finds_transitive_dependants_and_rules(tmp_path):
    package = _annotated_project(tmp_path)
    (package / "main.py").write_text("from app.api import route\n\ndef main():\n    return route()\n")
    run(tmp_path, [1, 2], "test", False, [], True, True, True, False, None,
        repo_root=tmp_path, extensions=[".py"])
    report = impact_report(tmp_path, "app/service.py", [".py"])
    assert report["ok"] is True
    assert [item["path"] for item in report["dependants"]] == ["app/api.py", "app/main.py"]
    assert "app/service.py" in report["rules"]


def test_impact_unknown_query_is_not_ok(tmp_path):
    _annotated_project(tmp_path)
    report = impact_report(tmp_path, "missing_symbol", [".py"])
    assert report["ok"] is False
    assert report["matches"] == []


def test_doctor_distinguishes_errors_and_optional_warnings(tmp_path):
    report = doctor_report(tmp_path)
    assert report["ok"] is False
    assert any(check["code"] == "manifest" and check["status"] == "error"
               for check in report["checks"])
    (tmp_path / ".codedna").write_text("project: demo\nagent_sessions: []\n")
    report = doctor_report(tmp_path)
    assert not any(check["status"] == "error" for check in report["checks"])
    assert any(check["status"] == "warning" for check in report["checks"])


def test_verify_cli_json_has_stable_exit_contract(tmp_path):
    _annotated_project(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "codedna_tool.cli", "verify", str(tmp_path),
         "--extensions", "py", "--json"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout)["command"] == "verify"


def test_impact_cli_unknown_query_exits_one(tmp_path):
    _annotated_project(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "codedna_tool.cli", "impact", "missing",
         "--path", str(tmp_path), "--extensions", "py", "--json"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 1
    assert json.loads(result.stdout)["matches"] == []


def _git(tmp_path, *args, when=None):
    env = {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
        "PATH": __import__("os").environ["PATH"], "HOME": str(tmp_path),
    }
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"2026-01-{when:02d}T12:00:00+0000"
    subprocess.run(["git", "-C", str(tmp_path), "-c", "commit.gpgsign=false", *args],
                   check=True, capture_output=True, env=env)


def _committed_project(tmp_path):
    package = _annotated_project(tmp_path)
    service = package / "service.py"
    service.write_text(service.read_text().replace("rules:   none", "rules:   ids are never reused"))
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "init", when=1)
    return package


def test_changed_scope_hides_legacy_drift_but_reports_new_drift(tmp_path):
    package = _committed_project(tmp_path)
    service = package / "service.py"
    service.write_text(service.read_text().replace("create_user", "register_user", 1))
    _git(tmp_path, "commit", "-q", "-am", "legacy drift", when=2)
    assert verify_repository(tmp_path, [".py"])["ok"] is False
    scoped = verify_repository(tmp_path, [".py"], changed_base="HEAD")
    assert scoped["ok"] is True and scoped["changed_files"] == []
    (package / "api.py").write_text("def route():\n    return 1\n\ndef extra():\n    return 2\n")
    scoped = verify_repository(tmp_path, [".py"], changed_base="HEAD")
    assert scoped["changed_files"] == ["app/api.py"]
    assert not any(item["code"] == "export_drift" and item["path"] == "app/service.py"
                   for item in scoped["issues"])


def test_changed_scope_reports_stale_caller_in_unchanged_file(tmp_path):
    package = _committed_project(tmp_path)
    api = package / "api.py"
    api.write_text(api.read_text().replace("from app.service import create_user\n", ""))
    scoped = verify_repository(tmp_path, [".py"], changed_base="HEAD")
    issue = next(item for item in scoped["issues"] if item["code"] == "used_by_drift")
    assert issue["path"] == "app/service.py" and "app/api.py" in issue["evidence"]


def test_review_rules_warns_only_when_body_outruns_header(tmp_path):
    package = _committed_project(tmp_path)
    service = package / "service.py"
    assert verify_repository(tmp_path, [".py"], review_rules=True)["issues"] == []
    service.write_text(service.read_text().replace("return 1", "return 2"))
    _git(tmp_path, "commit", "-q", "-am", "body only", when=2)
    report = verify_repository(tmp_path, [".py"], review_rules=True)
    issue = next(item for item in report["issues"] if item["code"] == "rules_review")
    assert issue["severity"] == "warning" and issue["path"] == "app/service.py"
    assert "create_user" in issue["evidence"]
    assert report["ok"] is True
    service.write_text(service.read_text().replace(
        "rules:   ids are never reused", "rules:   ids are never reused; 2 is the new sentinel"))
    _git(tmp_path, "commit", "-q", "-am", "confirm rules", when=3)
    assert verify_repository(tmp_path, [".py"], review_rules=True)["issues"] == []
    service.write_text(service.read_text().replace("return 2", "return 3"))
    report = verify_repository(tmp_path, [".py"], review_rules=True)
    assert "uncommitted" in next(i for i in report["issues"] if i["code"] == "rules_review")["evidence"]


def test_review_rules_without_git_degrades_to_warning(tmp_path):
    _annotated_project(tmp_path)
    report = verify_repository(tmp_path, [".py"], changed_base="HEAD", review_rules=True)
    assert [item["code"] for item in report["issues"]] == ["git_unavailable"]
    assert report["ok"] is True and "changed_files" not in report


def test_verify_cli_changed_and_review_flags(tmp_path):
    package = _committed_project(tmp_path)
    service = package / "service.py"
    service.write_text(service.read_text().replace("return 1", "return 2"))
    done = subprocess.run(
        [sys.executable, "-m", "codedna_tool.cli", "verify", str(tmp_path),
         "--base", "HEAD", "--review-rules", "--json"],
        capture_output=True, text=True,
    )
    report = json.loads(done.stdout)
    assert done.returncode == 0
    assert report["changed_base"] == "HEAD" and report["changed_files"] == ["app/service.py"]
    assert [item["code"] for item in report["issues"]] == ["rules_review"]


def test_verify_is_clean_right_after_init(tmp_path):
    (tmp_path / "shapes.py").write_text(
        "import contextlib\n\nwith contextlib.suppress(ImportError):\n    import json\n\n"
        "try:\n    import nope\n    HAS_NOPE = True\nexcept ImportError:\n    HAS_NOPE = False\n\n"
        "def api():\n    return 1\n")
    (tmp_path / "many.go").write_text(
        "package many\n\n" + "".join(f"func Export{n}() int {{ return {n} }}\n\n" for n in range(60)))
    run(tmp_path, [1, 2], "test", False, [], False, True, True, False, None,
        repo_root=tmp_path, extensions=[".py", ".go"])
    assert "(+" in (tmp_path / "many.go").read_text()
    report = verify_repository(tmp_path, [".py", ".go"])
    assert report["files_checked"] == 2
    assert report["issues"] == []


def test_installed_text_never_suggests_foreign_pypi_package():
    from pathlib import Path

    import codedna_tool.cli as cli
    source = Path(cli.__file__).read_text(encoding="utf-8").split('"""', 2)[2]
    assert "pip install codedna" not in source
    for hint in source.split("pip install 'codedna[")[1:]:
        assert "] @ git+https://github.com/Larens94/codedna.git" in hint.split("'", 1)[0]
