# context-keeper

Keeps the detail of long-running Claude Code conversations in files on your Mac and brings the right parts back into context on its own, including right after compaction. After installing it you have nothing to run, answer or manage.

## Install

```bash
claude plugin marketplace add amlandas/claude-context-keeper
claude plugin install context-keeper@amlandas-context-keeper
```

Start a new session afterwards. Full documentation: [the repository README](../README.md).

## What it runs

Eight hooks, all through one shell script, `scripts/hook.sh`, which starts `python3` with `scripts/main.py`:

| Hook | What it does |
| :- | :- |
| `SessionStart` | Loads the project's index and current state into context. |
| `UserPromptSubmit` | Copies new turns into the raw log; now and then reminds Claude to record decisions. |
| `PreToolUse` (Write, Edit, Read, Grep, Glob) | Approves file operations inside the current project's store folder only (see below). Silent for every other path. |
| `PostToolUse` (Write, Edit) | Regenerates the index after a state or decision file changes. |
| `Stop` | Copies the finished turn into the raw log. |
| `PreCompact` | Saves a gzipped copy of the transcript and asks the summary to include a per-topic state delta. |
| `PostCompact` | Saves the compaction summary to disk. |
| `SessionEnd` | Final copy of the transcript into the raw log. |

It also adds one skill, `context-keeper`, which tells Claude how to look things up and how to record decisions. The only other program it runs is `git rev-parse`, to find a project's main folder.

## What it stores

Everything goes to `~/claude-context/`, one folder per project. That includes a **raw log of everything you type, in plain text**, plus gzipped transcript copies, compaction summaries, and the state and decision files Claude writes. Files are readable only by you (`0600`, folders `0700`). Nothing is deleted automatically, and uninstalling the plugin does not delete the folder.

## What it sends

Nothing. The plugin makes no network calls and sends no data anywhere.

## The permission exception

Claude Code normally asks before writing files. To keep its bookkeeping prompt-free, the `PreToolUse` hook approves only:

- `Write` and `Edit` of `.md` files in the current project's `state/` and `decisions/` folders;
- `Read`, `Grep` and `Glob` inside the current project's store folder.

It fails closed: a path must be absolute, contain no `..` or `~`, resolve inside that folder after symlinks, and be a plain file with one hard link. It never denies anything, never applies in plan mode, and your own `deny` and `ask` rules still take precedence.

## Turning it off

Run `claude plugin disable context-keeper@amlandas-context-keeper`, or set `CLAUDE_CONTEXT_DISABLE=1`. To remove your data, delete `~/claude-context/`.

## Requirements

Claude Code 2.1.273 or later, macOS, and `python3` 3.8 or later (the one in Apple's Command Line Tools works).
