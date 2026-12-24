"""test_hooks.py — Agent hook events, merge-safe installation, instruction block.

exports: RULE | project(tmp_path) | test_each_agent_receives_the_rule_of_the_imported_file(project, tmp_path_factory, agent) | test_session_start_explains_the_commands(project, agent, event) | test_silent_when_there_is_nothing_to_say(project, tmp_path_factory) | test_hook_command_never_fails(project, agent, stdin) | CONFIGS | test_install_merges_and_is_idempotent(tmp_path, agent) | test_install_leaves_unreadable_settings_untouched(tmp_path) | test_cline_scripts_are_named_after_events_and_keep_user_scripts(tmp_path) | test_instruction_block_is_added_updated_and_never_duplicated(tmp_path) | test_running_agent_is_detected_from_its_environment() | test_plain_install_sets_up_the_running_agent_offline(tmp_path)
used_by: none
rules:   Payloads mirror each agent's documented input; these tests do not start any real agent.
agent:   claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_install | cover seven agents, config merging, silence and failure cases
message: 
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from codedna_tool.hooks import HOOK_AGENTS, add_instruction_block, detect_running_agent, hook_response, install_hooks

RULE = "amount is in cents"


@pytest.fixture
def project(tmp_path):
    (tmp_path / ".codedna").write_text("project: shop\nagent_sessions: []\n", encoding="utf-8")
    (tmp_path / "billing.py").write_text(
        f'"""billing.py — bills.\n\nexports: total()\nused_by: page.py → total\nrules:   {RULE}\n'
        'agent:   m | p | 2026-01-01 | s | x\n"""\ndef total():\n    return 1\n', encoding="utf-8")
    (tmp_path / "page.py").write_text("from billing import total\nprint(total())\n", encoding="utf-8")
    return tmp_path


def _events(root):
    page = str(root / "page.py")
    patch = "*** Begin Patch\n*** Update File: page.py\n@@\n-a\n+b\n*** Add File: new.py\n+x\n*** End Patch"
    return {
        "claude": {"cwd": str(root), "hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": page}},
        "codex": {"cwd": str(root), "hook_event_name": "PreToolUse", "tool_name": "apply_patch", "tool_input": {"command": patch}},
        "gemini": {"cwd": str(root), "hook_event_name": "AfterTool", "tool_name": "read_file", "tool_input": {"file_path": "page.py"}},
        "cursor": {"workspace_roots": [str(root)], "hook_event_name": "postToolUse", "tool_name": "Read", "tool_input": {"path": page}},
        "copilot": {"cwd": str(root), "toolName": "view", "toolArgs": json.dumps({"path": page})},
        "cline": {"workspaceRoots": [str(root)], "hookName": "PreToolUse",
                  "preToolUse": {"toolName": "read_file", "parameters": {"path": "page.py"}}},
        "opencode": {"cwd": str(root), "tool_name": "read", "tool_input": {"filePath": page}},
    }


def _text(agent, payload):
    if agent in {"claude", "codex", "gemini"}:
        return payload["hookSpecificOutput"]["additionalContext"]
    return payload[{"cursor": "additional_context", "copilot": "additionalContext",
                    "cline": "contextModification", "opencode": "context"}[agent]]


@pytest.mark.parametrize("agent", HOOK_AGENTS)
def test_each_agent_receives_the_rule_of_the_imported_file(project, tmp_path_factory, agent):
    payload = hook_response(agent, _events(project)[agent], tmp_path_factory.mktemp("elsewhere"))
    assert RULE in _text(agent, payload)


@pytest.mark.parametrize("agent,event", [
    ("claude", {"hook_event_name": "SessionStart", "source": "startup"}),
    ("codex", {"hook_event_name": "SessionStart", "source": "startup"}),
    ("gemini", {"hook_event_name": "SessionStart", "source": "startup"}),
    ("cursor", {"hook_event_name": "sessionStart"}),
    ("copilot", {"source": "new"}),
    ("cline", {"hookName": "TaskStart"}),
])
def test_session_start_explains_the_commands(project, agent, event):
    text = _text(agent, hook_response(agent, event, project))
    assert "codedna context" in text and "shop" in text


def test_silent_when_there_is_nothing_to_say(project, tmp_path_factory):
    event = _events(project)["claude"]
    assert hook_response("claude", {**event, "tool_input": {"file_path": str(project / "missing.py")}}, project) is None
    assert hook_response("claude", {**event, "tool_name": "Bash", "tool_input": {"command": "ls"}}, project) is None
    assert hook_response("claude", {**event, "hook_event_name": "Stop", "tool_name": ""}, project) is None
    (project / ".codedna").unlink()
    assert hook_response("claude", event, project) is None


@pytest.mark.parametrize("agent,stdin", [("claude", "not json"), ("claude", "[]"), ("claude", ""),
                                         ("nobody", "{}"), ("codex", '{"tool_input": 3, "tool_name": "x", "cwd": 5}')])
def test_hook_command_never_fails(project, agent, stdin):
    done = subprocess.run([sys.executable, "-m", "codedna_tool.cli", "hook", agent], input=stdin, text=True,
                          capture_output=True, cwd=project, env={**os.environ, "PYTHONPATH": os.getcwd()})
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


CONFIGS = {"claude": ".claude/settings.local.json", "codex": ".codex/hooks.json", "gemini": ".gemini/settings.json",
           "cursor": ".cursor/hooks.json", "copilot": ".github/hooks/codedna.json"}


@pytest.mark.parametrize("agent", CONFIGS)
def test_install_merges_and_is_idempotent(tmp_path, agent):
    path = tmp_path / CONFIGS[agent]
    path.parent.mkdir(parents=True)
    mine = {"command": "my-linter"}
    path.write_text(json.dumps({"theme": "dark", "hooks": {
        "PreToolUse": [{"matcher": "Edit", "hooks": [mine, {"command": "bash tools/claude_hook_codedna.sh"}]}]}}))
    install_hooks(tmp_path, agent)
    first = path.read_text()
    data = json.loads(first)
    assert data["theme"] == "dark"
    assert data["hooks"]["PreToolUse"][0] == {"matcher": "Edit", "hooks": [mine]}
    assert f"codedna hook {agent}" in first and "claude_hook_codedna" not in first
    assert "SKIP" in install_hooks(tmp_path, agent)[0]
    assert path.read_text() == first


def test_install_leaves_unreadable_settings_untouched(tmp_path):
    path = tmp_path / ".gemini/settings.json"
    path.parent.mkdir()
    path.write_text('{ // my comment\n "theme": "dark" }')
    assert "left unchanged" in install_hooks(tmp_path, "gemini")[0]
    assert path.read_text() == '{ // my comment\n "theme": "dark" }'


def test_cline_scripts_are_named_after_events_and_keep_user_scripts(tmp_path):
    (tmp_path / ".clinerules").write_text("my rules\n")
    install_hooks(tmp_path, "cline")
    hooks = tmp_path / ".clinerules/hooks"
    assert (tmp_path / ".clinerules/rules.md").read_text() == "my rules\n"
    assert os.access(hooks / "PreToolUse", os.X_OK) and os.access(hooks / "TaskStart", os.X_OK)
    (hooks / "PreToolUse").write_text("#!/bin/sh\necho mine\n")
    assert any("SKIP" in line for line in install_hooks(tmp_path, "cline"))
    assert (hooks / "PreToolUse").read_text() == "#!/bin/sh\necho mine\n"


def test_instruction_block_is_added_updated_and_never_duplicated(tmp_path):
    path = tmp_path / "CLAUDE.md"
    path.write_text("# Mine\nkeep\n")
    assert add_instruction_block(path) == "added"
    assert add_instruction_block(path) == "unchanged"
    path.write_text(path.read_text().replace("codedna impact", "old command") + "after\n")
    assert add_instruction_block(path) == "updated"
    text = path.read_text()
    assert text.startswith("# Mine\nkeep\n") and text.endswith("after\n")
    assert text.count("codedna:start") == 1 and "old command" not in text


def test_running_agent_is_detected_from_its_environment():
    assert detect_running_agent({"CLAUDECODE": "1"}) == "claude"
    assert detect_running_agent({"GEMINI_CLI": "1"}) == "gemini"
    assert detect_running_agent({}) is None


def test_plain_install_sets_up_the_running_agent_offline(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in {"CLAUDECODE"}}
    env |= {"GEMINI_CLI": "1", "HTTPS_PROXY": "http://127.0.0.1:9", "PYTHONPATH": os.getcwd()}
    done = subprocess.run([sys.executable, "-m", "codedna_tool.cli", "install"], cwd=tmp_path, env=env,
                          text=True, capture_output=True, stdin=subprocess.DEVNULL)
    assert done.returncode == 0 and "FAIL" not in done.stdout, done.stdout + done.stderr
    assert "codedna context" in (tmp_path / "GEMINI.md").read_text()
    assert "codedna hook gemini" in (tmp_path / ".gemini/settings.json").read_text()
