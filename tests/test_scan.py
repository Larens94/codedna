"""test_scan.py — Contract tests for `codedna scan` and the import edges it relies on.

exports: test_scan_is_read_only_without_codedna_setup(tmp_path) | test_scan_ranks_by_dependents_then_reach_and_ignores_tests(tmp_path) | test_scan_drops_files_once_a_rule_is_written(tmp_path) | test_scan_handles_import_cycles_and_no_imports(tmp_path) | test_is_test_path_matches_names_not_substrings() | test_scan_cli_json_and_missing_path(tmp_path) | test_parent_directory_imports_reach_the_graph(tmp_path) | test_init_on_one_file_writes_real_callers_and_touches_nothing_else(tmp_path)
used_by: none
related: tests/test_audit.py — same temporary-repository style for read-only commands
rules:   Fixtures must stay free of .codedna and headers unless the test is about written rules:
scan has to work on a repository that has never seen CodeDNA.
agent:   claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_scan | cover ranking, zero-write contract, parent imports and single-file init
message: 
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_langs | read sources BOM-free (utf-8-sig)
"""

from __future__ import annotations

import json
import subprocess
import sys

from codedna_tool.audit import verify_repository
from codedna_tool.scan import is_test_path, render_scan, scan_report


def _cli(*args, cwd):
    return subprocess.run([sys.executable, "-m", "codedna_tool.cli", *args],
                          cwd=cwd, capture_output=True, text=True, encoding="utf-8")


def _project(tmp_path):
    (tmp_path / ".git").mkdir()
    app = tmp_path / "app"
    app.mkdir()
    (app / "__init__.py").write_text("")
    (app / "core.py").write_text("def base():\n    return 1\n")
    (app / "mid.py").write_text("from app.core import base\n\ndef mid():\n    return base()\n")
    (app / "a.py").write_text("from app.mid import mid\nfrom app.core import base\n")
    (app / "b.py").write_text("from app.mid import mid\n")
    (tmp_path / "tests").mkdir()
    for n in range(4):
        (tmp_path / "tests" / f"test_{n}.py").write_text("from app.b import mid\n")
    return app


def _snapshot(root):
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_scan_is_read_only_without_codedna_setup(tmp_path):
    _project(tmp_path)
    before = _snapshot(tmp_path)
    done = _cli("scan", ".", cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert "Nothing was modified." in done.stdout
    assert "codedna init app/core.py --no-llm" in done.stdout
    assert _snapshot(tmp_path) == before


def test_scan_ranks_by_dependents_then_reach_and_ignores_tests(tmp_path):
    _project(tmp_path)
    report = scan_report(tmp_path, [".py"])
    assert report["hotspots"] == [
        {"path": "app/core.py", "dependents": 2, "reach": 3},
        {"path": "app/mid.py", "dependents": 2, "reach": 2},
    ]
    assert (report["shared_files"], report["shared_without_rules"]) == (2, 2)
    # The tie on dependents must be broken by reach even when the list is cut there.
    assert [i["path"] for i in scan_report(tmp_path, [".py"], top=1)["hotspots"]] == ["app/core.py"]
    assert scan_report(tmp_path, [".py"], top=0)["hotspots"] == []


def test_scan_drops_files_once_a_rule_is_written(tmp_path):
    app = _project(tmp_path)
    header = '"""{0}.py — x.\n\nexports: {0}()\nused_by: none\nrules:   {1}\nagent:   t\n"""\n'
    (app / "core.py").write_text(header.format("core", "base() is cached per process") + "def base():\n    return 1\n")
    (app / "mid.py").write_text(header.format("mid", "none") + "from app.core import base\n\ndef mid():\n    return base()\n")
    assert [i["path"] for i in scan_report(tmp_path, [".py"])["hotspots"]] == ["app/mid.py"]
    (app / "mid.py").write_text(header.format("mid", "none")
                                + 'def mid():\n    """Mid.\n\n    Rules:   never negative\n    """\n    return 1\n')
    report = scan_report(tmp_path, [".py"])
    assert report["hotspots"] == [] and report["shared_without_rules"] == 0
    assert "Every shared file has at least one written rule." in render_scan(report)


def test_scan_handles_import_cycles_and_no_imports(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / "x.py").write_text("import y\n")
    (tmp_path / "y.py").write_text("import x\n")
    assert [i["reach"] for i in scan_report(tmp_path, [".py"])["hotspots"]] == [1, 1]
    (tmp_path / "y.py").write_text("")
    (tmp_path / "x.py").write_text("")
    assert "nothing to rank" in render_scan(scan_report(tmp_path, [".py"]))


def test_is_test_path_matches_names_not_substrings():
    for rel in ("tests/a.py", "src/__tests__/a.ts", "pkg/x_test.go", "src/a.test.tsx", "conftest.py", "a/FooTest.php",
                "Src/Lib.Tests/A.cs", "lib/src/jvmTest/kotlin/A.kt"):
        assert is_test_path(rel), rel
    for rel in ("contest.py", "src/helper/testing/index.ts", "latest/a.py", "src/attest.ts", "src/testimony.py", "src/latest/a.kt"):
        assert not is_test_path(rel), rel


def test_scan_cli_json_and_missing_path(tmp_path):
    _project(tmp_path)
    done = _cli("scan", str(tmp_path), "--json", "--top", "1", cwd=tmp_path)
    assert json.loads(done.stdout)["hotspots"][0]["path"] == "app/core.py"
    assert _cli("scan", str(tmp_path / "gone"), cwd=tmp_path).returncode == 2


def test_parent_directory_imports_reach_the_graph(tmp_path):
    (tmp_path / ".git").mkdir()
    deep = tmp_path / "src" / "a" / "b"
    deep.mkdir(parents=True)
    (tmp_path / "src" / "types.ts").write_text("export type T = string\n")
    (deep / "use.ts").write_text("import type { T } from '../../types'\nexport const t: T = ''\n")
    (tmp_path / "src" / "util.rb").write_text("def util; end\n")
    (deep / "use.rb").write_text("require_relative '../../util'\n")
    found = {i["path"]: i["dependents"] for i in scan_report(tmp_path, [".ts", ".rb"])["hotspots"]}
    assert found == {"src/types.ts": 1, "src/util.rb": 1}


def test_init_on_one_file_writes_real_callers_and_touches_nothing_else(tmp_path):
    app = _project(tmp_path)
    (tmp_path / "types.ts").write_text("export type T = string\n")
    (app / "use.ts").write_text("import type { T } from '../types'\nexport const t: T = ''\n")
    before = _snapshot(tmp_path)
    assert _cli("init", "app/core.py", "--no-llm", cwd=tmp_path).returncode == 0
    assert _cli("init", "types.ts", "--no-llm", cwd=tmp_path).returncode == 0
    after = _snapshot(tmp_path)
    assert {p.name for p in after if after[p] != before.get(p)} == {"core.py", "types.ts"}
    text = (app / "core.py").read_text(encoding="utf-8")
    assert "app/a.py → base" in text and "app/mid.py → base" in text
    assert "used_by: app/use.ts" in (tmp_path / "types.ts").read_text(encoding="utf-8")
    assert verify_repository(tmp_path)["issues"] == []
