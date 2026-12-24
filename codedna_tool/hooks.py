"""hooks.py — Connect AI agents to CodeDNA: hook events, hook configs, instruction block.

exports: _TIMEOUT_SECONDS | _MAX_FILES | _PATH_KEYS | _PATCH_FILE | _BLOCK_START | _BLOCK_END | INSTRUCTION_BLOCK | _MODE_TEXT | _EDIT_TOOLS | installed_hooks(root) | hook_response(agent, event, fallback_root) | HOOK_AGENTS | _CLINE_SCRIPT | _OPENCODE_PLUGIN | install_hooks(root, agent) | detect_running_agent(environ) | add_instruction_block(path)
used_by: codedna_tool/audit.py → installed_hooks
         codedna_tool/cli.py → HOOK_AGENTS, add_instruction_block, detect_running_agent, hook_response, install_hooks
         tests/test_docs.py → HOOK_AGENTS, _config
         tests/test_hooks.py → HOOK_AGENTS, INSTRUCTION_BLOCK, _session_text, add_instruction_block, detect_running_agent, hook_response, install_hooks
related: codedna_tool/context.py — builds the rules text delivered by these hooks
rules:   A hook MUST never fail, block or delay an agent for long: any problem means "print nothing, exit 0".
↳ tests/test_hooks.py::test_hook_command_never_fails
Every agent runs the same `codedna hook <agent>` command. Never install copies of scripts into
the user's project: they go stale and need the network.
User config is merged, never replaced; a file that is not plain JSON is left untouched.
↳ tests/test_hooks.py::test_install_merges_and_is_idempotent
Gemini, Cursor and OpenCode cannot add context BEFORE an edit, so they are hooked on file READ:
the agent reads a file before changing it, which still puts the rules in front of the edit.
Copilot, Cline and Gemini run project hooks only in trusted folders; Cline sends lists as JSON text.
Field names were taken from the packages of Codex 0.180, Copilot 1.0.129, Cline 3.0.77, Gemini CLI
0.74.1 and OpenCode plugin 1.19.6; Cursor only from search results of its docs.
agent:   claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_install | one hook command for seven agents, JSON merge installer, instruction block
message: "no live session was run in Cursor, Codex, Copilot, Cline, Gemini or OpenCode: only their documented payload shapes are tested"
claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_limits | ran the real Codex, Copilot, Cline, Gemini and OpenCode programs against a scripted model; fixed Cline file lists
message: "@prev: verified for all but Cursor, which could not be started here. OpenCode waits for its own npm install whenever a plugin folder exists (also with an empty plugin) if npm is unreachable"
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional

_TIMEOUT_SECONDS = 15
_MAX_FILES = 3
_PATH_KEYS = ("file_path", "filePath", "path", "absolute_path", "target_file", "fileName")
_PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Delete) File: (.+)$", re.MULTILINE)
_BLOCK_START = "<!-- codedna:start -->"
_BLOCK_END = "<!-- codedna:end -->"

INSTRUCTION_BLOCK = f"""{_BLOCK_START}
## CodeDNA

Source files in this repository carry a header with `exports:`, `used_by:`, `rules:` and `agent:`.
It holds what the code alone does not say. Optional fields: `related:` (files with the same logic that
do not import each other), `wiki:` (a page to read before editing), `message:` (open notes between agents).

1. Before editing a file, run `codedna context <file>` (a hook may already have shown you its output).
   It prints the rules of that file and of the files it imports. Treat `rules:` as hard constraints.
2. Before changing or removing a public name, run `codedna impact <file>` and check the callers it lists.
3. File without a header: run `codedna init <file> --no-llm`. Then replace `rules: none` with a real
   constraint, only if you verified one in the code. Never invent a rule.
4. When you find a constraint or fix a bug, add it to `rules:`: what must or must not be done, and why.
   A constraint on one function goes in its docstring as `Rules: ...`.
   If a test proves it, add `↳ path/to/test.py::test_name` on the next line.
5. After editing, append one line under `agent:` (keep the last 5):
   `<model> | <provider> | <YYYY-MM-DD> | <session_id> | <what you did and noticed>`
   Not sure yet? Put the open question under it as `message: "..."` for the next agent.
   Same logic in a file that is not imported? List it: `related: path/to/file.py — what they share`.
6. Before finishing, run `codedna refresh .` and then `codedna verify . --changed`.
7. Close the session with `codedna session append --agent <model> --provider <provider> --session-id <id>
   --task "<task>" --changed <files> --message "<what the next agent should know>"`, commit `.codedna` with your work, and add the trailers
   `AI-Agent:`, `AI-Provider:`, `AI-Session:`, `AI-Visited:` and `AI-Message:` to your commits.

Also available: `codedna scan .` (most imported files with no written rule), `codedna check .` (coverage),
`codedna manifest . --no-llm` (package map in `.codedna`), `codedna wiki sync .` (one-page project overview),
`codedna doctor` (is the setup complete). `mode:` in `.codedna` sets the depth: `human` leaves out
`message:`; `semi` is the default; `agent` also names data variables `<type>_<shape>_<domain>_<origin>`.
Ask the user before `codedna init .` or `codedna mode <value>`: they affect the whole project.

Full protocol: https://github.com/Larens94/codedna
{_BLOCK_END}
"""


_MODE_TEXT = {
    "human": "leave message: out",
    "semi": "use message: for open questions",
    "agent": "use message: for open questions and name data variables <type>_<shape>_<domain>_<origin>",
}
_EDIT_TOOLS = {"edit", "write", "multiedit", "apply_patch", "write_to_file", "replace_in_file", "editor"}


# ── Events ───────────────────────────────────────────────────────────────────

def _tool(event: Mapping[str, Any]) -> tuple[str, Any]:
    """Return (tool name, arguments) from any agent's event."""
    for nested in ("preToolUse", "postToolUse"):  # Cline
        inner = event.get(nested)
        if isinstance(inner, dict):
            return str(inner.get("toolName") or inner.get("tool") or ""), inner.get("parameters")
    arguments = event.get("tool_input", event.get("toolArgs"))
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            pass
    return str(event.get("tool_name") or event.get("toolName") or ""), arguments


def _edited_files(arguments: Any) -> list[str]:
    if isinstance(arguments, str):
        return _PATCH_FILE.findall(arguments)
    if not isinstance(arguments, dict):
        return []
    for key in _PATH_KEYS:
        if isinstance(arguments.get(key), str) and arguments[key]:
            return [arguments[key]]
    for key in ("files", "file_paths", "paths"):  # Cline reads several files in one call
        value = arguments.get(key)
        if isinstance(value, str) and value.startswith("["):  # ... and sends the list as JSON text
            try:
                value = json.loads(value)
            except ValueError:
                continue
        if isinstance(value, list):
            entries = [item.get("path") if isinstance(item, dict) else item for item in value]
            return [item for item in entries if isinstance(item, str) and item]
    # Codex sends the whole patch as text; new files ("Add File") have no rules to show yet.
    for key in ("command", "input", "patch"):
        if isinstance(arguments.get(key), str):
            return _PATCH_FILE.findall(arguments[key])
    return []


def _needs_header(root: Path, file: str) -> bool:
    """True for a supported source file without a CodeDNA header, new files included."""
    from codedna_tool.cli import _DEFAULT_SKIP_DIRS, _get_extension
    from codedna_tool.context import _header_rules
    from codedna_tool.languages import SUPPORTED_EXTENSIONS

    path = (root / file).resolve()
    if _get_extension(path) not in {".py", *SUPPORTED_EXTENSIONS} or root.resolve() not in path.parents:
        return False
    if _DEFAULT_SKIP_DIRS & set(path.relative_to(root.resolve()).parts):
        return False
    return not path.exists() or _header_rules(path, root.resolve()) is None


def installed_hooks(root: Path) -> list[str]:
    """List the agents whose CodeDNA hook is present in this project."""
    files = {agent: _config(agent)[0] for agent in HOOK_AGENTS if agent not in {"cline", "opencode"}}
    files |= {"cline": ".clinerules/hooks/PreToolUse", "opencode": ".opencode/plugins/codedna.js"}
    found = []
    for agent, rel in files.items():
        candidates = [rel, ".claude/settings.json"] if agent == "claude" else [rel]
        for candidate in candidates:
            try:
                text = (root / candidate).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if f"codedna hook {agent}" in text:
                found.append(agent)
                break
    return found


def _session_text(root: Path) -> str:
    text = (
        "[CodeDNA] Source files here carry a header: exports, used_by, rules, agent. "
        "Treat rules: as hard constraints. "
        "Before editing: `codedna context <file>` prints the rules of the file and of what it imports. "
        "Before changing a public name: `codedna impact <file>`. "
        "No header yet: `codedna init <file> --no-llm`, then write only rules you verified. "
        "Found a constraint: add it to rules:. After editing: append an agent: line. "
        "Before finishing: `codedna refresh .`, `codedna verify . --changed`, then record the session with "
        "`codedna session append` and commit .codedna with your work."
    )
    try:
        manifest = (root / ".codedna").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return text
    project = re.search(r"^project:\s*(.+)$", manifest, re.MULTILINE)
    if project:
        text += f" Project: {project.group(1).strip()}; recent sessions are in .codedna."
    mode = re.search(r"^mode:\s*(\w+)", manifest, re.MULTILINE)
    if mode and mode.group(1) in _MODE_TEXT:
        text += f" Mode {mode.group(1)}: {_MODE_TEXT[mode.group(1)]}."
    if re.search(r"^packages:\s*\{\}\s*$", manifest, re.MULTILINE):
        text += " No package map yet: `codedna manifest . --no-llm` writes one."
    if (root / "docs/codedna-wiki.md").is_file():
        text += " Project overview: docs/codedna-wiki.md."
    return text


def _wrap(agent: str, event_name: str, text: str) -> dict[str, Any]:
    if agent == "cursor":
        return {"additional_context": text}
    if agent == "copilot":
        return {"additionalContext": text}
    if agent == "cline":
        return {"cancel": False, "contextModification": text}
    if agent == "opencode":
        return {"context": text}
    return {"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": text}}


def hook_response(agent: str, event: Mapping[str, Any], fallback_root: Path) -> Optional[dict[str, Any]]:
    """Answer one hook event in the agent's own output format, or None to stay silent.

    Rules:   Silent outside projects that have a .codedna file, so a hook configured globally
             does nothing elsewhere. Never raises.
    """
    from codedna_tool.audit import _project_root
    from codedna_tool.context import hook_payload

    try:
        workspace = event.get("cwd") or (event.get("workspace_roots") or event.get("workspaceRoots") or [None])[0]
        root = _project_root(Path(workspace) if isinstance(workspace, str) and workspace else fallback_root)
        if not (root / ".codedna").is_file():
            return None
        name = str(event.get("hook_event_name") or event.get("hookName") or event.get("hookEventName") or "")
        tool, arguments = _tool(event)
        if not tool:
            if name.lower().replace("_", "") in {"sessionstart", "taskstart", "agentstart"} or "source" in event:
                return _wrap(agent, name or "SessionStart", _session_text(root))
            return None
        texts = []
        for file in list(dict.fromkeys(_edited_files(arguments)))[:_MAX_FILES]:
            payload = hook_payload(root, {"tool_input": {"file_path": file}})
            if payload:
                texts.append(payload["hookSpecificOutput"]["additionalContext"])
            if tool.lower() in _EDIT_TOOLS and _needs_header(root, file):
                rel = (root / file).resolve().relative_to(root.resolve()).as_posix()
                texts.append(f"[CodeDNA] {rel} has no header. After this edit: `codedna init {rel} --no-llm`, "
                             "then replace `rules: none` if you verified a constraint.")
        return _wrap(agent, name or "PreToolUse", "\n\n".join(texts)) if texts else None
    except Exception:
        return None


# ── Installation ─────────────────────────────────────────────────────────────

def _command(agent: str) -> str:
    # Rules: must stay a no-op for teammates who do not have the CLI installed.
    return f"command -v codedna >/dev/null 2>&1 && codedna hook {agent} || true"


def _claude_style(agent: str, tool_event: str, matcher: str, timeout: int) -> dict[str, Any]:
    entry = {"type": "command", "command": _command(agent), "timeout": timeout}
    return {"hooks": {"SessionStart": [{"hooks": [entry]}],
                      tool_event: [{"matcher": matcher, "hooks": [entry]}]}}


def _config(agent: str) -> tuple[str, dict[str, Any]]:
    """Return (project-relative config file, content CodeDNA needs in it)."""
    if agent == "claude":
        return ".claude/settings.local.json", _claude_style(
            agent, "PreToolUse", "Write|Edit|MultiEdit", _TIMEOUT_SECONDS)
    if agent == "codex":
        return ".codex/hooks.json", _claude_style(agent, "PreToolUse", "apply_patch|Edit|Write", _TIMEOUT_SECONDS)
    if agent == "gemini":  # milliseconds
        return ".gemini/settings.json", _claude_style(agent, "AfterTool", "read_file", _TIMEOUT_SECONDS * 1000)
    if agent == "cursor":
        entry = {"command": _command(agent), "timeout": _TIMEOUT_SECONDS}
        return ".cursor/hooks.json", {"version": 1, "hooks": {
            "sessionStart": [entry], "postToolUse": [{**entry, "matcher": "Read"}]}}
    entry = {"type": "command", "bash": _command(agent), "timeoutSec": _TIMEOUT_SECONDS}
    return ".github/hooks/codedna.json", {"version": 1, "hooks": {
        "sessionStart": [entry], "postToolUse": [{**entry, "matcher": "view"}]}}


HOOK_AGENTS = ("claude", "codex", "cursor", "copilot", "gemini", "cline", "opencode")

_CLINE_SCRIPT = """#!/usr/bin/env bash
# CodeDNA: shows the agent the rules of the file it is about to work on. Never blocks.
OUT=$(command -v codedna >/dev/null 2>&1 && codedna hook cline 2>/dev/null)
[ -n "$OUT" ] && printf '%s\\n' "$OUT" || printf '{"cancel": false}\\n'
"""

_OPENCODE_PLUGIN = """// codedna.js — CodeDNA for OpenCode: adds a file's rules to the result of reading it.
//
// exports: CodeDNAPlugin
// used_by: none
// rules:   Never throw and never block: any failure leaves the tool result as it was.
//          Written by `codedna install`; edit codedna_tool/hooks.py instead of this copy.
// agent:   claude-opus-5-6 | anthropic | 2026-12-24 | s_20261224_install | deliver rules through `codedna hook opencode`
import { spawn } from 'node:child_process'

const ask = (event, cwd) => new Promise((resolve) => {
  try {
    const child = spawn('codedna', ['hook', 'opencode'], { cwd, stdio: ['pipe', 'pipe', 'ignore'], timeout: 15000 })
    let out = ''
    child.stdout.on('data', (chunk) => { out += chunk })
    child.on('error', () => resolve(''))
    child.on('close', () => {
      try { resolve(JSON.parse(out).context || '') } catch { resolve('') }
    })
    child.stdin.on('error', () => {})
    child.stdin.end(JSON.stringify(event))
  } catch { resolve('') }
})

export const CodeDNAPlugin = async ({ directory }) => ({
  'tool.execute.after': async (input, output) => {
    if (input.tool !== 'read' || typeof output?.output !== 'string') return
    const context = await ask({ cwd: directory, tool_name: input.tool, tool_input: input.args }, directory)
    if (context) output.output += `\\n\\n${context}`
  },
})
"""


def _is_ours(group: Any) -> bool:
    text = json.dumps(group)
    return any(mark in text for mark in ("codedna hook ", "codedna context --hook", "tools/claude_hook_codedna.sh",
                                         "tools/claude_hook_stop.sh", "[CodeDNA]"))


def _merge(current: dict[str, Any], wanted: dict[str, Any]) -> dict[str, Any]:
    """Add CodeDNA's hook groups to a config, replacing only groups CodeDNA wrote earlier.

    Rules:   Groups are filtered hook by hook: a user hook that shares a group with ours survives.
    """
    merged = json.loads(json.dumps(current))
    for key, value in wanted.items():
        if key != "hooks":
            merged.setdefault(key, value)
    hooks = merged.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("hooks is not an object")
    for event in list(hooks):
        kept = []
        for group in hooks[event] if isinstance(hooks[event], list) else [hooks[event]]:
            if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                inner = [hook for hook in group["hooks"] if not _is_ours(hook)]
                if inner or not group["hooks"]:
                    kept.append({**group, "hooks": inner})
            elif not _is_ours(group):
                kept.append(group)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    for event, groups in wanted["hooks"].items():
        hooks.setdefault(event, []).extend(groups)
    return merged


def install_hooks(root: Path, agent: str) -> list[str]:
    """Install the hooks of one agent and return the lines to print.

    Rules:   Idempotent. Existing settings are merged; unreadable JSON is reported, never rewritten.
    """
    from codedna_tool.manifest_store import atomic_write_text

    if agent == "opencode":
        path = root / ".opencode" / "plugins" / "codedna.js"
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, _OPENCODE_PLUGIN)
        return ["  OK    opencode hooks -> .opencode/plugins/codedna.js"]
    if agent == "cline":
        lines = []
        folder = root / ".clinerules"
        if folder.is_file():  # Cline needs a directory once hooks exist
            text = folder.read_text(encoding="utf-8", errors="replace")
            folder.unlink()
            folder.mkdir()
            (folder / "rules.md").write_text(text, encoding="utf-8")
            lines.append("  INFO  .clinerules is now a folder; your text is in .clinerules/rules.md")
        (folder / "hooks").mkdir(parents=True, exist_ok=True)
        # Rules: Cline runs a hook only when the file is named exactly after the event, without extension.
        for name in ("TaskStart", "PreToolUse"):
            path = folder / "hooks" / name
            if path.exists() and "codedna hook" not in path.read_text(encoding="utf-8", errors="replace"):
                lines.append(f"  SKIP  .clinerules/hooks/{name} is yours; add this line to it: codedna hook cline")
                continue
            atomic_write_text(path, _CLINE_SCRIPT)
            path.chmod(0o755)
            lines.append(f"  OK    cline hooks -> .clinerules/hooks/{name}")
        return lines
    rel, wanted = _config(agent)
    path = root / rel
    current: dict[str, Any] = {}
    if path.exists():
        try:
            current = json.loads(path.read_text(encoding="utf-8-sig") or "{}")
            merged = _merge(current, wanted)
        except (ValueError, AttributeError, TypeError):
            return [f"  !!    {rel} is not plain JSON, left unchanged. Add this to it:",
                    json.dumps(wanted, indent=2)]
    else:
        merged = wanted
    if path.exists() and merged == current:
        return [f"  SKIP  {agent} hooks ({rel} already set up)"]
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
    lines = [f"  OK    {agent} hooks -> {rel}"]
    if agent == "codex":
        lines.append("        Codex asks you to approve new hooks: open /hooks once and trust them")
    elif agent in {"copilot", "cline", "gemini"}:
        lines.append(f"        {agent} runs project hooks only in folders you trust: accept when it asks")
    return lines


def detect_running_agent(environ: Mapping[str, str]) -> Optional[str]:
    """Name the agent whose shell is running this command, from the variables it sets."""
    for agent, names in (("claude", ("CLAUDECODE",)), ("gemini", ("GEMINI_CLI",)),
                         ("cursor", ("CURSOR_AGENT",)), ("codex", ("CODEX_THREAD_ID", "CODEX_SANDBOX")),
                         ("opencode", ("OPENCODE",)), ("copilot", ("COPILOT_CLI",)), ("cline", ("CLINE_ACTIVE",))):
        if any(environ.get(name) for name in names):
            return agent
    return None


def add_instruction_block(path: Path) -> str:
    """Put the CodeDNA block in an instruction file: 'created', 'added', 'updated' or 'unchanged'.

    Rules:   Text outside the markers belongs to the user and stays byte-identical. A file that
             already explains CodeDNA without markers is left alone.
    """
    from codedna_tool.manifest_store import atomic_write_text

    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, INSTRUCTION_BLOCK)
        return "created"
    text = path.read_bytes().decode("utf-8")
    start, end = text.find(_BLOCK_START), text.find(_BLOCK_END)
    if start != -1 and end > start:
        updated = text[:start] + INSTRUCTION_BLOCK.rstrip("\n") + text[end + len(_BLOCK_END):]
        state = "updated"
    elif "codedna" in text.lower() and "used_by:" in text:
        return "unchanged"
    else:
        updated = text.rstrip("\n") + "\n\n" + INSTRUCTION_BLOCK
        state = "added"
    if updated == text:
        return "unchanged"
    atomic_write_text(path, updated)
    return state
