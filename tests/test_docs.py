"""test_docs.py — Guards public documentation against stale product claims.

exports: ROOT | test_public_docs_share_canonical_product_facts() | test_agent_templates_use_current_workflow() | test_key_markdown_local_links_resolve() | test_challenge_board_never_ships_fictional_submissions() | test_site_describes_the_real_cli() | test_site_links_and_translations_resolve() | test_no_api_keys_in_tracked_files()
used_by: none
related: tests/test_cli.py — validates the commands documented here
rules:   exported module constants must be listed; keep assertions limited to stable product contracts, not editorial wording
agent:   gpt-5 | openai | 2026-08-21 | s_20260821_docs_consistency | added documentation drift guards
gpt-5 | openai | 2026-08-21 | s_20260821_axl | update public language contracts for experimental native AXL support
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_scan | forbid fictional rows on the public challenge board
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_site | the site is checked against the CLI, the hook files and the Italian table
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_security | no tracked file may hold an API key
message: "update these contracts only when language counts, protocol version, or canonical commands intentionally change"
"""

import os
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _read(relative_path: str) -> str:
    """Read a repository document as UTF-8.

    Rules: paths must remain repository-relative so the checks work in every clone.
    """
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_public_docs_share_canonical_product_facts() -> None:
    """Keep version and language-support claims aligned across public entry points.

    Rules: fail on obsolete claims that materially misrepresent released support.
    """
    for relative_path in ("README.md", "README-it.md", "codedna-plugin/README.md"):
        text = _read(relative_path)
        assert "languages-9" not in text
        assert "Supports 9 languages" not in text

    spec = _read("SPEC.md")
    assert "**Protocol version:** 0.9" in spec
    assert "0.9 (proposed)" not in spec
    assert "C/C++" not in spec

    languages = _read("docs/languages.md")
    assert "13 programming languages" in languages
    assert "29 registered extensions" in languages
    assert "AXL *(experimental)*" in languages
    assert "7 template families" in languages


def test_agent_templates_use_current_workflow() -> None:
    """Ensure installable agent instructions use the safe canonical workflow.

    Rules: structural mode must be the default example and sessions must use the atomic writer.
    """
    for relative_path in ("integrations/AGENTS.md", "integrations/CLAUDE.md"):
        text = _read(relative_path)
        assert "codedna init . --no-llm" in text
        assert "codedna session append" in text
        assert "annotates every .py file" not in text
        assert "Cost: ~$1–3" not in text

    quickstart = _read("QUICKSTART.md")
    assert "codedna install --path . --tools codex --no-wiki-sync" in quickstart
    assert "curl installer remains available as a prompt-only fallback" in quickstart


def test_key_markdown_local_links_resolve() -> None:
    """Verify repository-relative links in maintained entry-point documents.

    Rules: ignore web URLs and anchors; only local filesystem targets are provable here.
    """
    relative_paths = (
        "README.md",
        "README-it.md",
        "QUICKSTART.md",
        "CONTRIBUTING.md",
        "integrations/README.md",
        "codedna-plugin/README.md",
        "docs/languages.md",
    )
    for relative_path in relative_paths:
        path = ROOT / relative_path
        for target in re.findall(r"(?<!!)\[[^]]*\]\(([^)]+)\)", path.read_text(encoding="utf-8")):
            target = target.split()[0].strip("<>")
            if target.startswith(("http://", "https://", "#", "mailto:")):
                continue
            local_target = target.split("#", 1)[0]
            if local_target:
                assert (path.parent / local_target).exists(), f"{relative_path}: missing {target}"


def test_challenge_board_never_ships_fictional_submissions():
    import json
    root = Path(__file__).resolve().parents[1]
    board = json.loads((root / "docs" / "challenge-board.json").read_text(encoding="utf-8"))
    assert "demo" not in board
    assert not [row["handle"] for row in board["submissions"] if row.get("demo")]


def test_site_describes_the_real_cli() -> None:
    """Keep the public site in step with the commands, the agents and the files install writes.

    Rules: compare with the code, never with a copied list, so a new command or agent fails here first.
    """
    from codedna_tool.hooks import HOOK_AGENTS, _config

    commands = set(re.findall(r"^    ([a-z][a-z-]+)(?: |$)", subprocess.run(
        [sys.executable, "-m", "codedna_tool.cli", "--help"], capture_output=True, text=True, cwd=ROOT,
        env={**os.environ, "COLUMNS": "100"}, check=True).stdout, re.MULTILINE))
    assert "context" in commands
    install = _read("docs/install.html")
    text = re.sub(r"<[^>]+>", "", install + _read("docs/index.html"))
    assert set(re.findall(r"codedna ([a-z][a-z-]+) (?:\.|FILE|MODE|--)", text)) <= commands
    for command in commands - {"hook"}:
        assert f"codedna {command}" in text, f"{command} is not on the site"
    for agent in HOOK_AGENTS:
        assert f"codedna install --tools {agent}" in install
        if agent not in {"cline", "opencode"}:
            assert _config(agent)[0] in install, f"{agent}: wrong settings file on the site"


def test_site_links_and_translations_resolve() -> None:
    """Every local link and anchor exists, and every translated text on the home page has its Italian.

    Rules: a key missing in the IT table shows English silently, so it must fail here.
    """
    docs = ROOT / "docs"
    for page in docs.glob("*.html"):
        source = page.read_text(encoding="utf-8")
        for target in re.findall(r'(?:href|src)="([^"$]+)"', source):
            if re.match(r"[a-z]+:|//", target):
                continue
            path, _, anchor = target.partition("#")
            linked = docs / path if path else page
            assert linked.exists(), f"{page.name}: missing {target}"
            if anchor and linked.suffix == ".html":
                assert f'id="{anchor}"' in linked.read_text(encoding="utf-8"), f"{page.name}: missing {target}"
    home = (docs / "index.html").read_text(encoding="utf-8")
    keys = set(re.findall(r'data-i18n(?:-html)?="([^"]+)"', home))
    italian = set(re.findall(r'^  "(\w+)": ', home.split("const IT = {", 1)[1].split("\n};", 1)[0], re.MULTILINE))
    assert keys == italian


def test_no_api_keys_in_tracked_files() -> None:
    """Fail when a tracked file holds something shaped like a real credential.

    Rules: report the file name only, never the match — CI logs are public.
    """
    key = re.compile(
        rb"\bsk-(?:proj-|ant-|or-)?[A-Za-z0-9_-]*[0-9][A-Za-z0-9_-]{24,}|AIza[0-9A-Za-z_-]{35}|gh[pousr]_[A-Za-z0-9]{36}"
        rb"|github_pat_[A-Za-z0-9_]{40,}|AKIA[0-9A-Z]{16}|hf_[A-Za-z0-9]{34}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    )
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    paths = [ROOT / os.fsdecode(name) for name in listed.split(b"\0") if name]
    assert [str(p.relative_to(ROOT)) for p in paths if p.is_file() and key.search(p.read_bytes())] == []
