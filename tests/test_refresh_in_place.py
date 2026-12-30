"""test_refresh_in_place.py — refresh changes only exports:/used_by: and verify reads unions and defaults.

exports: HISTORY | COMMENT_LANGUAGES | test_repeated_fields_survive_in_order(tmp_path, name, prefix, code, caller, caller_code) | test_docblock_header_stays_a_docblock(tmp_path) | test_python_header_changes_only_structural_lines(tmp_path) | test_signatures_and_default_export_are_kept(tmp_path) | test_python_signature_follows_parameters_and_keeps_annotations(tmp_path) | test_every_repeated_rule_reaches_the_reader() | test_missing_structural_fields_are_added_without_touching_the_rest(tmp_path) | test_prose_after_used_by_is_not_deleted(tmp_path) | test_union_return_type_is_one_export(tmp_path, returns) | test_removed_export_after_a_union_is_still_reported(tmp_path) | test_default_exports_are_not_stale(tmp_path, code, declared) | test_exports_of_a_jsx_file_are_seen(tmp_path) | test_none_with_a_note_is_not_an_export(tmp_path, declared, code, expected) | test_wrong_default_export_is_still_stale(tmp_path) | test_capped_list_keeps_declared_entries_first_and_is_stable(tmp_path) | test_overloads_keep_one_entry_each() | test_one_export_per_line(tmp_path) | test_rule_text_that_starts_like_a_field_is_kept(tmp_path, name, template)
used_by: none
rules:   Compare whole files, not substrings: the defect was silent loss of lines nobody looked for.
Every refresh case MUST also check that a second refresh changes nothing and that verify is clean.
agent:   claude-opus-5-6 | anthropic | 2026-12-30 | s_20261230_inplace | cover repeated fields, kept signatures, unions and default exports
"""

from __future__ import annotations

from pathlib import Path

import pytest

from codedna_tool.audit import merge_exports, verify_repository
from codedna_tool.cli import FileInfo, _parse_lang_header, cmd_refresh

HISTORY = """\
related: one — first
related: two — second
rules:   first rule
         goes on here
rules:   second rule

rules:   third rule
agent:   m1 | p | 2026-01-01 | s_1 | one
         message: "about one"
agent:   m2 | p | 2026-01-02 | s_2 | two
         message: "about two"
"""

COMMENT_LANGUAGES = [
    ("lib.mjs", "//", "export function price() { return 1; }\n", "app.mjs", "import { price } from './lib.mjs';\n"),
    ("lib.js", "//", "export function price() { return 1; }\n", "app.js", "import { price } from './lib.js';\n"),
    ("lib.ts", "//", "export function price() { return 1; }\n", "app.ts", "import { price } from './lib';\n"),
    ("lib.rb", "#", "class Price\nend\n", "app.rb", "require_relative 'lib'\n"),
    ("Lib.php", "//", "class Lib {}\n", "app.php", "<?php\n$x = new Lib();\n"),
    ("Lib.vb", "'", "Public Class Lib\nEnd Class\n", "App.vb", "Public Class App\n  Dim x As Lib\nEnd Class\n"),
]


def _commented(text: str, prefix: str) -> str:
    return "".join(f"{prefix} {line}".rstrip() + "\n" for line in text.splitlines())


def _refresh(root) -> None:
    assert cmd_refresh(root, root, [], False, False) == 0


def _refresh_is_stable_and_clean(root, path) -> str:
    text = path.read_text(encoding="utf-8")
    _refresh(root)
    assert path.read_text(encoding="utf-8") == text
    assert [i for i in verify_repository(root)["issues"] if i["severity"] == "error"] == []
    return text


@pytest.mark.parametrize("name,prefix,code,caller,caller_code", COMMENT_LANGUAGES)
def test_repeated_fields_survive_in_order(tmp_path, name, prefix, code, caller, caller_code):
    opener = "<?php\n" if name.endswith(".php") else ""
    top = _commented(f"{name} — Prices.\n\nexports: gone\nused_by: none", prefix)
    rest = _commented(HISTORY, prefix) + "\n" + code
    path = tmp_path / name
    path.write_text(opener + top + rest, encoding="utf-8")
    (tmp_path / caller).write_text(caller_code, encoding="utf-8")
    _refresh(tmp_path)
    text = _refresh_is_stable_and_clean(tmp_path, path)
    assert text.endswith(rest)
    head = text[:-len(rest)]
    assert head.startswith(opener + _commented(f"{name} — Prices.\n", prefix))
    assert "gone" not in head and f"{prefix} used_by: {caller}" in head


def test_docblock_header_stays_a_docblock(tmp_path):
    path = tmp_path / "lib.mjs"
    path.write_text(
        "/**\n * lib.mjs — Prices.\n *\n * exports: gone\n * rules:   one\n * rules:   two\n"
        " * used_by: old.mjs\n *          older.mjs */\nexport function price() {}\n", encoding="utf-8")
    for caller in ("a.mjs", "b.mjs"):
        (tmp_path / caller).write_text("import { price } from './lib.mjs';\n", encoding="utf-8")
    _refresh(tmp_path)
    assert _refresh_is_stable_and_clean(tmp_path, path) == (
        "/**\n * lib.mjs — Prices.\n *\n * exports: price\n * rules:   one\n * rules:   two\n"
        " * used_by: a.mjs\n *          b.mjs */\nexport function price() {}\n")


def test_python_header_changes_only_structural_lines(tmp_path):
    path = tmp_path / "lib.py"
    before = '# leading note\nr"""lib.py — Prices.\n\nWhy it exists.\n\n'
    after = HISTORY + '"""\n\n\ndef price():\n    return 1\n'
    path.write_text(f"{before}exports: gone()\nused_by: none\n{after}", encoding="utf-8")
    (tmp_path / "app.py").write_text("from lib import price\n", encoding="utf-8")
    _refresh(tmp_path)
    assert _refresh_is_stable_and_clean(tmp_path, path) == (
        f"{before}exports: price()\nused_by: app.py → price\n{after}")


def test_signatures_and_default_export_are_kept(tmp_path):
    path = tmp_path / "lib.mjs"
    code = ("export default function calc(a, b) { return a + b; }\nexport function sum(a) { return a; }\n"
            "export const added = 1;\n")
    path.write_text("// lib.mjs — Prices.\n//\n"
                    "// exports: default function calc(a, b) -> number | null | gone(x) | sum(a) -> number\n"
                    "// used_by: none\n// rules:   none\n\n" + code, encoding="utf-8")
    _refresh(tmp_path)
    assert _refresh_is_stable_and_clean(tmp_path, path) == (
        "// lib.mjs — Prices.\n//\n"
        "// exports: default function calc(a, b) -> number | null | sum(a) -> number | added\n"
        "// used_by: none\n// rules:   none\n\n" + code)


def test_python_signature_follows_parameters_and_keeps_annotations(tmp_path):
    path = tmp_path / "lib.py"
    code = ('"""\n\n\ndef load(path, *, strict=False) -> dict | None:\n    return None\n\n\n'
            "def save(path, data):\n    return data\n\n\ndef added():\n    return 1\n")
    path.write_text('"""lib.py — Files.\n\nexports: load(path: str, *, strict=False) -> dict | None | save(path) -> int\n'
                    "used_by: none\nrules:   none\n" + code, encoding="utf-8")
    _refresh(tmp_path)
    assert _refresh_is_stable_and_clean(tmp_path, path) == (
        '"""lib.py — Files.\n\n'
        "exports: load(path: str, *, strict=False) -> dict | None | save(path, data) | added()\n"
        "used_by: none\nrules:   none\n" + code)


@pytest.mark.parametrize("name,template", [
    ("lib.mjs", "{}\nexport const a = 1;\n"), ("lib.py", '"""{}"""\n\n\ndef a():\n    pass\n'), ("lib.vue", "<!-- {}-->\n"),
])
def test_rule_text_that_starts_like_a_field_is_kept(tmp_path, name, template):
    rest = ("rules:   the parser reads\n         exports: entries one by one\nrules:   b\n\n"
            "used_by: is never written by hand\nagent:   m | p | 2026-01-01 | s | x\n")
    path = tmp_path / name
    header = f"{name} — A.\n\nexports: gone\nused_by: none\n{rest}"
    if name.endswith(".mjs"):
        header, rest = _commented(header, "//"), _commented(rest, "//")
    path.write_text(template.format(header), encoding="utf-8")
    (tmp_path / "app.py").write_text("import lib\n", encoding="utf-8")
    _refresh(tmp_path)
    text = path.read_text(encoding="utf-8")
    assert rest in text and text.count("exports:") == 2 and text.count("used_by:") == 2
    _refresh(tmp_path)
    assert path.read_text(encoding="utf-8") == text


def test_every_repeated_rule_reaches_the_reader():
    fields = _parse_lang_header(_commented("a.mjs — A.\n\nexports: none\n" + HISTORY, "//"), "//")
    for text in ("first rule", "goes on here", "second rule", "third rule"):
        assert text in fields["rules"]
    assert "one — first" in fields["related"] and "two — second" in fields["related"]
    assert "m1" in fields["agent"] and "m2" in fields["agent"]
    assert "about one" in fields["message"] and "about two" in fields["message"]


def test_missing_structural_fields_are_added_without_touching_the_rest(tmp_path):
    slashes, block = tmp_path / "a.mjs", tmp_path / "b.mjs"
    slashes.write_text("// a.mjs — A.\n//\n// rules:   one\n// rules:   two\n\nexport const a = 1;\n", encoding="utf-8")
    block.write_text("/** rules: one\n * rules: two\n */\nexport const b = 1;\n", encoding="utf-8")
    _refresh(tmp_path)
    assert _refresh_is_stable_and_clean(tmp_path, slashes) == (
        "// a.mjs — A.\n//\n// exports: a\n// used_by: none\n// rules:   one\n// rules:   two\n\nexport const a = 1;\n")
    assert block.read_text(encoding="utf-8") == (
        "/**\n * exports: b\n * used_by: none\n * rules: one\n * rules: two\n */\nexport const b = 1;\n")


def test_prose_after_used_by_is_not_deleted(tmp_path):
    path = tmp_path / "lib.py"
    path.write_text('"""lib.py — Files.\n\nexports: gone()\nused_by: none\n\nA note.\n"""\n\n\ndef load():\n    pass\n',
                    encoding="utf-8")
    _refresh(tmp_path)
    assert _refresh_is_stable_and_clean(tmp_path, path) == (
        '"""lib.py — Files.\n\nexports: load()\nused_by: none\n\nA note.\n"""\n\n\ndef load():\n    pass\n')


@pytest.mark.parametrize("returns", [
    "dict | None", "str|None", "list[int | str] | None", "Path | Missing | None", "dict[str, int] | pd.DataFrame",
])
def test_union_return_type_is_one_export(tmp_path, returns):
    (tmp_path / "lib.py").write_text(
        f'"""lib.py — Files.\n\nexports: load(x) -> {returns} | LIMIT\nused_by: none\nrules:   none\n"""\n\n'
        "LIMIT = 1\n\n\ndef load(x):\n    return None\n", encoding="utf-8")
    assert verify_repository(tmp_path)["issues"] == []


def test_removed_export_after_a_union_is_still_reported(tmp_path):
    (tmp_path / "lib.py").write_text(
        '"""lib.py — Files.\n\nexports: load(x) -> dict | None | OLD_LIMIT | old_name | drop(y)\nused_by: none\n"""\n\n\n'
        "def load(x):\n    return None\n", encoding="utf-8")
    issue, = verify_repository(tmp_path)["issues"]
    assert issue["evidence"] == "stale=['OLD_LIMIT', 'drop', 'old_name']; missing=[]"


@pytest.mark.parametrize("code,declared", [
    ("export default function calc(a) {}\n", "default function calc(a) -> number"),
    ("export default function calc(a) {}\n", "default calc(a)"),
    ("export default function calc(a) {}\n", "default | calc"),
    ("export default class Calc {}\n", "default class Calc"),
    ("export default { port: 1 };\nexport const a = 1;\n", "default | a"),
    ("export default { port: 1 };\nexport const a = 1;\n", "default config object | a"),
    ("export default async () => 1;\nexport const a = 1;\n", "default (handler) | a"),
    ("const calc = 1;\nexport default calc;\nexport const a = 1;\n", "default calc | a"),
])
def test_default_exports_are_not_stale(tmp_path, code, declared):
    path = tmp_path / "lib.mjs"
    text = f"// lib.mjs — Prices.\n//\n// exports: {declared}\n// used_by: none\n// rules:   none\n\n{code}"
    path.write_text(text, encoding="utf-8")
    assert verify_repository(tmp_path)["issues"] == []
    _refresh(tmp_path)
    assert path.read_text(encoding="utf-8") == text


def test_exports_of_a_jsx_file_are_seen(tmp_path):
    path = tmp_path / "Card.tsx"
    text = ("// Card.tsx — Card.\n//\n// exports: Title(text) -> ReactNode | default function Card()\n"
            "// used_by: none\n// rules:   none\n\n"
            "export function Title({ text }: { text: string }) {\n  return <h1 style={{ margin: 0 }}>{text} — l'ora</h1>;\n}\n\n"
            "export default function Card() {\n  return <Title text=\"a\" />;\n}\n")
    path.write_text(text, encoding="utf-8")
    (tmp_path / "cast.ts").write_text(
        "// cast.ts — Cast.\n//\n// exports: a | b\n// used_by: none\n\n"
        "export const a = <string>value;\nexport const b = 1;\n", encoding="utf-8")
    assert verify_repository(tmp_path)["issues"] == []
    _refresh(tmp_path)
    assert path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("declared,code,expected", [
    ("none (entry point)", "", "none (entry point)"),
    ("none (entry point)", "export const a = 1;\n", "a"),
    ("noneOf(list) -> boolean", "export function noneOf(list) {}\n", "noneOf(list) -> boolean"),
])
def test_none_with_a_note_is_not_an_export(tmp_path, declared, code, expected):
    path = tmp_path / "lib.mjs"
    header = "// lib.mjs — Run.\n//\n// exports: {}\n// used_by: none\n// rules:   none\n\n"
    path.write_text(header.format(declared) + code, encoding="utf-8")
    _refresh(tmp_path)
    assert _refresh_is_stable_and_clean(tmp_path, path) == header.format(expected) + code


def test_wrong_default_export_is_still_stale(tmp_path):
    (tmp_path / "lib.mjs").write_text(
        "// lib.mjs — Prices.\n//\n// exports: default function old(a)\n// used_by: none\n\n"
        "export default function calc(a) {}\n", encoding="utf-8")
    (tmp_path / "none.mjs").write_text(
        "// none.mjs — Prices.\n//\n// exports: default | a\n// used_by: none\n\nexport const a = 1;\n", encoding="utf-8")
    assert [i["evidence"] for i in verify_repository(tmp_path)["issues"]] == [
        "stale=['old']; missing=['calc']", "stale=['default']; missing=[]"]


def test_capped_list_keeps_declared_entries_first_and_is_stable(tmp_path):
    path = tmp_path / "lib.mjs"
    code = "".join(f"export function f{n}(a) {{}}\n" for n in range(30))
    path.write_text("// lib.mjs — Many.\n//\n// exports: f25(a) -> number | gone\n// used_by: none\n// rules:   none\n\n"
                    + code, encoding="utf-8")
    _refresh(tmp_path)
    text = _refresh_is_stable_and_clean(tmp_path, path)
    names = " | ".join(f"f{n}" for n in range(19))
    assert text.splitlines()[2] == f"// exports: f25(a) -> number | {names} | (+10 more)"


def test_overloads_keep_one_entry_each():
    info = FileInfo(path=Path("P.x"), rel="P.x", exports=["P", "P::of(long a): int", "P::of(String a): int"], deps={},
                    docstring=None, has_codedna=True, funcs=[], parseable=True)
    assert merge_exports("P | P::of(int a): int | P::of(String a): int", info) == (
        "P | P::of(long a): int | P::of(String a): int")


def test_one_export_per_line(tmp_path):
    path = tmp_path / "lib.mjs"
    path.write_text(
        "// lib.mjs — Prices.\n//\n// exports: calc(a) -> number — adds the\n//          taxes to the price\n"
        "//          gone(b)\n//          sum(b)\n// used_by: none\n// rules:   none\n\n"
        "export function calc(a) {}\nexport function sum(b) {}\n", encoding="utf-8")
    issue, = verify_repository(tmp_path)["issues"]
    assert issue["evidence"] == "stale=['gone']; missing=[]"
    _refresh(tmp_path)
    assert _refresh_is_stable_and_clean(tmp_path, path) == (
        "// lib.mjs — Prices.\n//\n// exports: calc(a) -> number — adds the\n//          taxes to the price\n"
        "//          sum(b)\n// used_by: none\n// rules:   none\n\n"
        "export function calc(a) {}\nexport function sum(b) {}\n")
