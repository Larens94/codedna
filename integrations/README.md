# CodeDNA: Integration Guide

```bash
pipx install git+https://github.com/Larens94/codedna.git
codedna install                        # finds the agent in use
codedna install --tools cursor codex   # or name them
```

| Agent | `--tools` | Instructions | When the rules reach the agent |
|---|---|---|---|
| **Claude Code** | `claude` | `CLAUDE.md` | before each edit |
| **Codex** | `codex` | `AGENTS.md` | before each edit; approve the hooks once in `/hooks` |
| **Cline** | `cline` | `.clinerules` | when it reads or edits a file, from the next step |
| **Cursor** | `cursor` | `.cursorrules` | when it reads a file |
| **GitHub Copilot** | `copilot` | `.github/copilot-instructions.md` | when it reads a file |
| **Gemini CLI** | `gemini` | `GEMINI.md` | when it reads a file |
| **OpenCode** | `opencode` | `AGENTS.md` | when it reads a file |
| **Aider** | `aider` | `AGENTS.md`; start with `aider --read AGENTS.md` | instructions only |
| **Windsurf** | `windsurf` | `.windsurfrules` | instructions only |
| **Roo Code** | `roo` | `.roorules` | instructions only |
| **Antigravity** | `agents` | `AGENTS.md` + `.agent/workflows/codedna.md` | instructions only |

## What gets installed

- **An instruction block** between `<!-- codedna:start -->` and `<!-- codedna:end -->`. Running `codedna install` again updates the block and nothing outside it.
- **Hooks** that call `codedna hook <agent>`. At session start they explain the commands. While the agent works they show the `rules:` of the file and of the files it imports. They print nothing when there is nothing to say, never block, and do nothing for teammates without the CLI.

| Agent | Hook file |
|---|---|
| Claude Code | `.claude/settings.local.json` |
| Codex | `.codex/hooks.json` |
| Cursor | `.cursor/hooks.json` |
| Copilot | `.github/hooks/codedna.json` |
| Gemini CLI | `.gemini/settings.json` |
| Cline | `.clinerules/hooks/TaskStart`, `.clinerules/hooks/PreToolUse` |
| OpenCode | `.opencode/plugins/codedna.js` |

`.claude/settings.local.json` is personal. To share the Claude Code hooks with your team, move its `hooks` section to `.claude/settings.json` and commit it.

## If the agent shows no rules

1. Start a new session: hooks are read at startup.
2. Run `codedna context <file>`. If it prints no rules, none are written for that file or its imports.
3. Check that `.codedna` exists in the project root. Without it the hooks stay silent.
4. Codex: open `/hooks` and approve the CodeDNA entries.
5. Copilot, Cline, Gemini CLI: the folder must be trusted. For Cline without a terminal set `CLINE_TRUST_WORKSPACE=1`.

## Older script-based hooks

`cursor-hooks/`, `copilot-hooks/`, `cline-hooks/` and `opencode-plugin/` in this folder are the previous integration and are no longer installed. The Cursor scripts were copied without the `hooks.json` that starts them, and the Cline scripts had a `.sh` extension that Cline does not look for.
