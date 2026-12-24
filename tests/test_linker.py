"""test_linker.py — Import resolution per language, header size and byte-safe writes.

exports: CASES | test_edges_point_to_declaring_files(tmp_path, language) | test_init_then_verify_is_clean(tmp_path, language) | test_production_code_never_links_to_tests(tmp_path) | test_reset_index_sees_new_files(tmp_path) | test_used_by_is_capped_production_first_and_verifies(tmp_path) | test_annotating_keeps_bom_and_crlf(tmp_path) | test_non_utf8_source_is_never_rewritten(tmp_path) | test_template_header_is_verified_and_refreshed_in_place(tmp_path, name, extension) | test_init_and_verify_agree_on_source_root_imports(tmp_path) | test_second_refresh_changes_nothing(tmp_path, capsys) | test_focused_lookup_equals_full_index(tmp_path, monkeypatch, language, parallel) | test_parallel_scan_equals_plain_scan(tmp_path, monkeypatch) | test_one_deeply_nested_file_does_not_stop_the_scan(tmp_path) | test_super_inside_inline_module_means_the_same_file(tmp_path) | test_empty_file_read_first_is_harmless(tmp_path, extension) | test_rust_sources_without_cargo_toml(tmp_path)
used_by: none
rules:   Each language case builds a tiny repo and asserts exact file edges, including the ones that
must NOT exist. Accuracy on real repositories was measured against compilers, not here.
agent:   claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_langs | cover ten languages, reset_index, used_by cap, BOM/CRLF/non-UTF-8 writes
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_limits | add VB.NET, Rust re-exports and focused lookup equality
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_lastcaller | a caller that never existed is now a warning; Rust without Cargo.toml
message:
"""

from __future__ import annotations

import pytest

from codedna_tool.audit import _scan_repository, verify_repository
from codedna_tool.cli import _USED_BY_CAP, _fmt_used_by, cmd_refresh, run_lang_files


def _write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _edges(root, extension):
    infos, *_rest = _scan_repository(root, [extension], [])
    return {(rel, dep) for rel, info in infos.items() for dep in info.deps if dep in infos}


CASES = {
    "go": (".go", {
        "go.mod": "module example.com/app\n\ngo 1.22\n",
        "main.go": 'package main\n\nimport (\n\t"fmt"\n\tst "example.com/app/store"\n)\n\n'
                   "func main() { fmt.Println(st.Open()); helper() }\n",
        "util.go": "package main\n\nfunc helper() {}\n",
        "shadow.go": "package main\n\nfunc other() { helper := 1; _ = helper }\n",
        "store/store.go": "package store\n\nfunc Open() int { return limit }\n",
        "store/unused.go": "package store\n\nfunc Unused() {}\n",
        "store/const.go": "package store\n\nconst (\n\tlimit = 3\n)\n",
    }, {("main.go", "store/store.go"), ("main.go", "util.go"), ("store/store.go", "store/const.go")}),
    "java": (".java", {
        "core/src/main/java/a/Money.java": "package a;\npublic class Money {}\n",
        "core/src/main/java/a/Bill.java": "package a;\n// Tax is only a comment\npublic class Bill { Money m; }\n",
        "core/src/main/java/a/Tax.java": "package a;\npublic class Tax {}\n",
        "app/src/main/java/b/App.java": "package b;\nimport a.Bill;\nimport java.util.List;\nclass App { Bill b; }\n",
        "app/src/main/java/b/Star.java": "package b;\nimport a.*;\nclass Star { Tax t; }\n",
    }, {("core/src/main/java/a/Bill.java", "core/src/main/java/a/Money.java"),
        ("app/src/main/java/b/App.java", "core/src/main/java/a/Bill.java"),
        ("app/src/main/java/b/Star.java", "core/src/main/java/a/Tax.java")}),
    "kotlin": (".kt", {
        "lib/src/commonMain/kotlin/a/Clock.kt": "package a\nexpect class Clock\n",
        "lib/src/jvmMain/kotlin/a/Clock.kt": "package a\nactual class Clock\n",
        "lib/src/jsMain/kotlin/a/Clock.kt": "package a\nactual class Clock\n",
        "lib/src/jvmMain/kotlin/a/Use.kt": "package a\nfun use(c: Clock) = round(1)\n",
        "lib/src/commonMain/kotlin/a/Maths.kt": "package a\nfun round(x: Int) = x\n",
    }, {("lib/src/jvmMain/kotlin/a/Use.kt", "lib/src/commonMain/kotlin/a/Clock.kt"),
        ("lib/src/jvmMain/kotlin/a/Use.kt", "lib/src/jvmMain/kotlin/a/Clock.kt"),
        ("lib/src/jvmMain/kotlin/a/Use.kt", "lib/src/commonMain/kotlin/a/Maths.kt")}),
    "csharp": (".cs", {
        "Lib/Order.cs": "namespace Shop.Core\n{\n    public class Order { }\n}\n",
        "Lib/Audit.cs": "namespace Shop.Core;\npublic class AuditAttribute { }\n",
        "App/Page.cs": "using Shop.Core;\nnamespace Shop.Web;\n[Audit]\npublic class Page { Order o; }\n",
        "App/Other.cs": "namespace Other.Web;\npublic class Lone { Order o; }\n",
    }, {("App/Page.cs", "Lib/Order.cs"), ("App/Page.cs", "Lib/Audit.cs")}),
    "php": (".php", {
        "src/Billing/Invoice.php": "<?php\nnamespace App\\Billing;\nclass Invoice { public Line $l; }\n",
        "src/Billing/Line.php": "<?php\nnamespace App\\Billing;\nclass Line {}\n",
        "src/Web/Page.php": "<?php\nnamespace App\\Web;\nuse App\\Billing\\{Invoice, Line as Row};\nclass Page {}\n",
        "src/Web/Full.php": "<?php\nnamespace App\\Web;\nclass Full { function f() { return new \\App\\Billing\\Line; } }\n",
        "src/Web/None.php": "<?php\nnamespace App\\Web;\n// Invoice\nclass None { function f() { return new Invoice; } }\n",
    }, {("src/Billing/Invoice.php", "src/Billing/Line.php"), ("src/Web/Page.php", "src/Billing/Invoice.php"),
        ("src/Web/Page.php", "src/Billing/Line.php"), ("src/Web/Full.php", "src/Billing/Line.php")}),
    "rust": (".rs", {
        "Cargo.toml": '[workspace]\nmembers = ["core-lib", "app"]\n',
        "core-lib/Cargo.toml": '[package]\nname = "core-lib"\n',
        "core-lib/src/lib.rs": "pub mod money;\nmod tax;\n",
        "core-lib/src/money.rs": "use super::tax::rate;\npub struct Money;\n",
        "core-lib/src/tax.rs": "pub fn rate() {}\n",
        "app/Cargo.toml": '[package]\nname = "app"\n',
        "app/src/main.rs": "use core_lib::{money::Money, money};\nuse serde::Serialize;\nfn main() {}\n",
    }, {("core-lib/src/lib.rs", "core-lib/src/money.rs"), ("core-lib/src/lib.rs", "core-lib/src/tax.rs"),
        ("core-lib/src/money.rs", "core-lib/src/tax.rs"), ("app/src/main.rs", "core-lib/src/money.rs")}),
    "rust-reexports": (".rs", {
        "Cargo.toml": '[package]\nname = "kit"\n',
        "src/lib.rs": "mod inner;\npub use inner::deep::Item;\n#[macro_use]\nmod macros;\n",
        "src/macros.rs": "#[macro_export]\nmacro_rules! shout { () => {} }\n",
        "src/inner/mod.rs": "pub mod deep;\n",
        "src/inner/deep.rs": 'const S: &str = "a \\\n  b";\npub struct Item;\n'
                             "#[cfg(test)]\nmod tests {\n    use super::*;\n    fn t() { shout!(); }\n}\n",
        "tests/api.rs": "mod common;\nuse kit::Item;\n",
        "tests/common.rs": "use crate::other;\n",
        "tests/suite/main.rs": "mod part;\n",
        "tests/suite/part.rs": "// kit::Item only in a comment\nfn x() {}\n",
    }, {("src/lib.rs", "src/inner/mod.rs"), ("src/lib.rs", "src/macros.rs"), ("src/lib.rs", "src/inner/deep.rs"),
        ("src/inner/mod.rs", "src/inner/deep.rs"), ("src/inner/deep.rs", "src/macros.rs"),
        ("tests/api.rs", "tests/common.rs"), ("tests/api.rs", "src/lib.rs"), ("tests/api.rs", "src/inner/deep.rs"),
        ("tests/common.rs", "tests/api.rs"), ("tests/suite/main.rs", "tests/suite/part.rs")}),
    "vbnet": (".vb", {
        "Shop/Shop.vbproj": "<Project><PropertyGroup><RootNamespace>Shop</RootNamespace></PropertyGroup></Project>",
        "Shop/Money.vb": "Public Class Money\n    Public Class Nested\n    End Class\nEnd Class\n",
        "Shop/Helpers.vb": "Public Module Helpers\n    Public Function Round(x As Integer) As Integer\n"
                           "    End Function\nEnd Module\n",
        "Shop/Bill.vb": "' Tax is only a comment\nPublic Class Bill\n    Private total As Money\n"
                        "    Sub Add()\n        Dim x = Round(1)\n    End Sub\nEnd Class\n",
        "Shop/Tax.vb": "Namespace Rates\n    Public Class Tax\n    End Class\nEnd Namespace\n",
        "App/App.vbproj": "<Project><PropertyGroup><RootNamespace>App</RootNamespace></PropertyGroup></Project>",
        "App/Main.vb": "Imports System\nImports Shop.Rates\nPublic Class Main\n    Dim t As New Tax\nEnd Class\n",
        "App/Lone.vb": "Public Class Lone\n    Dim t As Tax\nEnd Class\n",
    }, {("Shop/Bill.vb", "Shop/Money.vb"), ("Shop/Bill.vb", "Shop/Helpers.vb"), ("App/Main.vb", "Shop/Tax.vb")}),
    "swift": (".swift", {
        "Sources/Kit/Model.swift": "public struct Model {}\n",
        "Sources/Kit/Store.swift": "final class Store { let m: Model }\n",
        "Sources/App/Main.swift": "import Kit\nlet m = Model()\n",
        "Sources/Other/Lone.swift": "let m: Model? = nil\n",
    }, {("Sources/Kit/Store.swift", "Sources/Kit/Model.swift"), ("Sources/App/Main.swift", "Sources/Kit/Model.swift")}),
    "typescript": (".ts", {
        "tsconfig.json": '{\n  // aliases\n  "compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]},},\n}\n',
        "packages/ui/package.json": '{"name": "@acme/ui", "main": "dist/index.js"}',
        "packages/ui/src/index.ts": "export * from './button.js'\n",
        "packages/ui/src/button.ts": "export const b = 1\n",
        "src/db.ts": "export const db = 1\n",
        "src/app.ts": "import { db } from '@/db'\nimport { b } from '@acme/ui'\nimport x from 'react'\n",
        "src/lazy.ts": "const d = require('./db')\nconst p = import('./app')\n// import './nope'\n",
    }, {("packages/ui/src/index.ts", "packages/ui/src/button.ts"), ("src/app.ts", "src/db.ts"),
        ("src/app.ts", "packages/ui/src/index.ts"), ("src/lazy.ts", "src/db.ts"), ("src/lazy.ts", "src/app.ts")}),
    "ruby": (".rb", {
        "config/application.rb": "module Demo; end\n",
        "app/models/user.rb": "class User < ApplicationRecord; end\n",
        "app/models/application_record.rb": "class ApplicationRecord; end\n",
        "app/controllers/admin/users_controller.rb": "class Admin::UsersController\n  def i = User.all\nend\n",
        "lib/tool/core.rb": "x = 1\n",
        "lib/tool.rb": "require 'tool/core'\nrequire 'json'\n",
    }, {("app/models/user.rb", "app/models/application_record.rb"),
        ("app/controllers/admin/users_controller.rb", "app/models/user.rb"), ("lib/tool.rb", "lib/tool/core.rb")}),
    "vue": (".vue", {
        "src/App.vue": "<script setup>\nimport Card from './Card.vue'\n</script>\n",
        "src/Card.vue": "<script>\nexport default {}\n</script>\n",
    }, {("src/App.vue", "src/Card.vue")}),
}


@pytest.mark.parametrize("language", CASES)
def test_edges_point_to_declaring_files(tmp_path, language):
    extension, files, expected = CASES[language]
    _write(tmp_path, files)
    assert _edges(tmp_path, extension) == expected


@pytest.mark.parametrize("language", CASES)
def test_init_then_verify_is_clean(tmp_path, language):
    extension, files, _expected = CASES[language]
    _write(tmp_path, files)
    run_lang_files(tmp_path, [extension], tmp_path, [], None, False, False, True, False, None)
    assert verify_repository(tmp_path, [extension])["issues"] == []


def test_production_code_never_links_to_tests(tmp_path):
    _write(tmp_path, {
        "src/main/java/a/App.java": "package a;\nclass App { Fake f; }\n",
        "src/test/java/a/Fake.java": "package a;\nclass Fake { App a; }\n",
    })
    assert _edges(tmp_path, ".java") == {("src/test/java/a/Fake.java", "src/main/java/a/App.java")}


def test_reset_index_sees_new_files(tmp_path):
    _write(tmp_path, {"A.java": "package a;\nclass A { B b; }\n"})
    assert _edges(tmp_path, ".java") == set()
    _write(tmp_path, {"B.java": "package a;\nclass B {}\n"})
    assert _edges(tmp_path, ".java") == {("A.java", "B.java")}


def test_used_by_is_capped_production_first_and_verifies(tmp_path):
    callers = {f"a_{n:02}_test.go": [] for n in range(5)} | {f"z{n:02}.go": [] for n in range(_USED_BY_CAP)}
    text = _fmt_used_by(callers)
    assert "_test.go" not in text and text.count("\n") == _USED_BY_CAP and "(+5 more" in text
    files = {f"src/m{n:02}.ts": "import { x } from './x'\n" for n in range(_USED_BY_CAP + 4)}
    _write(tmp_path, {"src/x.ts": "export const x = 1\n", **files})
    run_lang_files(tmp_path, [".ts"], tmp_path, [], None, False, False, True, False, None)
    assert "(+4 more" in (tmp_path / "src/x.ts").read_text(encoding="utf-8")
    assert verify_repository(tmp_path, [".ts"])["issues"] == []


def test_annotating_keeps_bom_and_crlf(tmp_path):
    body = b"namespace A\r\n{\r\n    public class B { }\r\n}\r\n"
    path = tmp_path / "B.cs"
    path.write_bytes(b"\xef\xbb\xbf" + body)
    run_lang_files(tmp_path, [".cs"], tmp_path, [], None, False, False, True, False, None)
    data = path.read_bytes()
    assert data.startswith(b"\xef\xbb\xbf//") and data.count(b"\xef\xbb\xbf") == 1
    assert data.endswith(body) and data.count(b"\n") == data.count(b"\r\n")
    assert verify_repository(tmp_path, [".cs"])["issues"] == []


def test_non_utf8_source_is_never_rewritten(tmp_path):
    path = tmp_path / "B.cs"
    raw = "namespace A { class B { } } // caffè\n".encode("latin-1")
    path.write_bytes(raw)
    run_lang_files(tmp_path, [".cs"], tmp_path, [], None, False, False, True, False, None)
    assert path.read_bytes() == raw


@pytest.mark.parametrize("name,extension", [
    ("a.blade.php", ".blade.php"), ("a.hbs", ".hbs"), ("a.vue", ".vue"), ("a.svelte", ".svelte"),
    ("a.j2", ".j2"), ("a.erb", ".erb"), ("a.cshtml", ".cshtml"),
])
def test_template_header_is_verified_and_refreshed_in_place(tmp_path, name, extension):
    path = tmp_path / name
    path.write_text("<p>exports: not a field</p>\n", encoding="utf-8")
    run_lang_files(tmp_path, [extension], tmp_path, [], None, False, False, True, False, None)
    clean = path.read_text(encoding="utf-8")
    assert verify_repository(tmp_path, [extension])["issues"] == []
    path.write_text(clean.replace("used_by: none", "used_by: gone.x → y").replace(
        "rules:   none", "rules:   keep me\n           second line"), encoding="utf-8")
    assert [i["code"] for i in verify_repository(tmp_path, [extension])["issues"]] == ["used_by_unproven"]
    text = path.read_text(encoding="utf-8")
    from codedna_tool.languages import get_adapter
    refreshed = get_adapter(extension).refresh_header(text, "none", "none")
    assert refreshed == text.replace("gone.x → y", "none")


def test_init_and_verify_agree_on_source_root_imports(tmp_path):
    _write(tmp_path, {
        "views/partials/row.blade.php": "<td></td>\n",
        "views/table.blade.php": "@include('partials.row')\n",
    })
    run_lang_files(tmp_path, [".blade.php"], tmp_path, [], None, False, False, True, False, None)
    assert "used_by: views/table.blade.php" in (tmp_path / "views/partials/row.blade.php").read_text(encoding="utf-8")
    assert verify_repository(tmp_path, [".blade.php"])["issues"] == []


def test_second_refresh_changes_nothing(tmp_path, capsys):
    _write(tmp_path, {"x.ts": "export const x = 1\n", "a.ts": "import './x'\n", "b.ts": "import './x'\n"})
    run_lang_files(tmp_path, [".ts"], tmp_path, [], None, False, False, True, False, None)
    cmd_refresh(tmp_path, tmp_path, [], False, False)
    assert "Refreshed 0 files" in capsys.readouterr().out


@pytest.mark.parametrize("parallel", [False, True])
@pytest.mark.parametrize("language", CASES)
def test_focused_lookup_equals_full_index(tmp_path, monkeypatch, language, parallel):
    from codedna_tool.languages import linker

    extension, files, _expected = CASES[language]
    _write(tmp_path, files)
    linker.reset_index()
    full = {path: linker.link_deps(path, tmp_path, []) for path in tmp_path.rglob(f"*{extension}")}
    if parallel:
        monkeypatch.setattr(linker, "_PARALLEL_FILES", 1)
    for path, links in full.items():
        assert linker.link_deps(path, tmp_path, [], focus=True) == links, path


def test_parallel_scan_equals_plain_scan(tmp_path, monkeypatch):
    from codedna_tool import cli

    for number, (_extension, files, _expected) in enumerate(CASES.values()):
        _write(tmp_path / f"p{number}", files)
    (tmp_path / "a.py").write_text("import b\n")
    (tmp_path / "b.py").write_text("x = 1\n")
    plain, *_rest = _scan_repository(tmp_path, None, [])
    monkeypatch.setattr(cli, "_PARALLEL_SCAN_FILES", 1)
    parallel, *_rest = _scan_repository(tmp_path, None, [])
    assert len(plain) > 40 and parallel == plain and list(parallel) == list(plain)


def test_one_deeply_nested_file_does_not_stop_the_scan(tmp_path):
    deep = "class Deep { int x = " + "(" * 1500 + "1" + ")" * 1500 + "; }\n"
    _write(tmp_path, {"Deep.java": "package a;\npublic " + deep, "Use.java": "package a;\nclass Use { Deep d; }\n"})
    assert _edges(tmp_path, ".java") == {("Use.java", "Deep.java")}


def test_super_inside_inline_module_means_the_same_file(tmp_path):
    _write(tmp_path, {
        "Cargo.toml": '[package]\nname = "kit"\n', "src/lib.rs": "mod ban;\n",
        "src/ban.rs": "// " + "x" * 90 + "\nuse std::fmt;\npub fn check() {}\n"
                      "#[cfg(test)]\nmod tests {\n    use super::check;\n    fn t() { super::check(); }\n}\n",
    })
    assert _edges(tmp_path, ".rs") == {("src/lib.rs", "src/ban.rs")}


@pytest.mark.parametrize("extension", [".ts", ".js", ".go", ".php", ".rs", ".java", ".kt", ".rb", ".cs", ".vb", ".swift"])
def test_empty_file_read_first_is_harmless(tmp_path, extension):
    from codedna_tool.languages import get_adapter

    path = tmp_path / f"empty{extension}"
    path.write_text("")
    assert type(get_adapter(extension))().extract_info(path, tmp_path).parseable


def test_rust_sources_without_cargo_toml(tmp_path):
    _write(tmp_path, {"src/main.rs": "mod parser;\nmod view;\n", "src/parser.rs": "pub struct Row;\n",
                      "src/view.rs": "use crate::parser::Row;\n"})
    assert _edges(tmp_path, ".rs") == {("src/main.rs", "src/parser.rs"), ("src/main.rs", "src/view.rs"),
                                       ("src/view.rs", "src/parser.rs")}
