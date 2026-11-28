# Context Keeper

A Claude Code plugin that keeps the detail of long-running conversations in files on your Mac and brings the right parts back into context on its own, including right after compaction.

After a one-time install there is nothing to run, answer or manage.

- **Surfaces:** the Claude Code CLI and the Code tab of the Claude desktop app, local sessions on a Mac. See [Cowork](#cowork) for that surface.
- **Privacy:** everything stays in `~/claude-context/` on your Mac. The plugin makes no network calls.
- **Requires:** Claude Code 2.1.273 or later and `python3` (any 3.8+; the one in Apple's Command Line Tools is fine).

## Install (one time)

Run these two commands in a terminal. They cover both the CLI and the desktop app's Code tab, because both read the same `~/.claude` settings.

```bash
claude plugin marketplace add amlandas/claude-context-keeper
```

```bash
claude plugin install context-keeper@amlandas-context-keeper
```

The first command clones this public repository from GitHub; no GitHub login is needed. To install from a local clone instead, pass the folder path to the first command in place of `amlandas/claude-context-keeper`.

Start a new session afterwards. Sessions that were already open pick the plugin up after `/reload-plugins` or a restart.

To confirm it is working, look at `~/claude-context/.plugin/hooks.log` after your first message. There should be a `session-start` line and a `user-prompt` line.

## What it does

| When | What happens | Who does it |
| :- | :- | :- |
| Every turn | New turns are copied from the session transcript into an append-only raw log, one file per session. | Script |
| A decision is made | Claude updates a short state file for the topic and adds a decision record. No prompt appears. | Claude |
| A state file changes | `INDEX.md` and `decisions.md` are regenerated. | Script |
| Before compaction | The full transcript is saved, gzipped. The compaction summary is asked to include a per-topic "state delta". | Script |
| After compaction | The summary is saved to disk. The index and current state are put back into context, and Claude is told to bring the state files up to date. | Script, then Claude |
| Session start or resume | The index and current state are loaded into context. | Script |

Capture is done by scripts because a script cannot forget. Claude only does the part that needs judgment: deciding what the current position on a topic is.

## Where things live

```text
~/claude-context/
  <project>/                 one folder per project (folder name plus a short hash of its path)
    INDEX.md                 generated: one line per file with path, topic, tags, status, last decision
    decisions.md             generated: dated log of what changed, why, and what it replaced
    state/<topic>.md         the current position on one topic
    decisions/<date>-<slug>.md   one file per decision
    log/<date>_<session>.md  raw prompts and work, append-only
    summaries/               compaction summaries
    snapshots/               full transcript at each compaction (gzip)
  .plugin/
    hooks.log                one line per hook run
    errors.log               anything that went wrong (empty when healthy)
```

A project is the folder a session starts in. Git worktrees map back to their main checkout, so the desktop app's worktree sessions share one store with the main folder.

### Staleness is a status, not an age

Each state file is `current`, `superseded` or `archived`. Superseded means a later iteration on the same topic replaced it; it carries a `superseded_by` link and a one-line reason. A file nobody has touched for months is still current if nothing replaced it. Only current files are loaded into context.

## The one permission exception

Claude Code normally asks before any write. This plugin adds one narrow exception so the bookkeeping never prompts you. Its `PreToolUse` hook approves only:

- `Write` and `Edit` of `.md` files in `~/claude-context/<project>/state/` and `~/claude-context/<project>/decisions/`
- `Read`, `Grep` and `Glob` inside `~/claude-context/<project>/`

where `<project>` is the current session's own project folder only. For every other path the hook prints nothing, so the normal prompt appears exactly as before. Details:

- It fails closed. A path is approved only if it is absolute, has no `..` or `~`, lies inside the project folder both as written and after symlinks are resolved, and is a plain file with a single hard link. Anything ambiguous gets the normal prompt.
- Other projects' folders are neither readable nor writable through the exception.
- The raw log, snapshots, summaries, the generated index and the plugin's own bookkeeping are not writable through the exception.
- A Glob or Grep is approved only when its pattern cannot reach outside the folder.
- The hook never denies anything and never applies in plan mode.
- Your own permission rules still win. Claude Code evaluates `deny` and `ask` rules after a hook's approval, so one rule such as `"deny": ["Edit(~/claude-context/**)"]` switches the exception off.

Reads are included because Claude Code also prompts for reads outside the project folder, and recall would otherwise interrupt you.

## Turning it off

```bash
claude plugin disable context-keeper@amlandas-context-keeper
```

Or set `CLAUDE_CONTEXT_DISABLE=1` in the environment to make every hook a no-op. Uninstalling does not delete `~/claude-context/`; remove that folder yourself if you want the data gone.

## Privacy and safety

- The raw log holds everything you type, in plain text, including anything you paste. Treat `~/claude-context/` like a private notebook: do not put it in a git repository or a synced folder you share.
- Files are created with owner-only permissions (`0600`, folders `0700`).
- Hooks never block a session. Each one exits with status 0 whatever happens, stops itself before its timeout, and writes failures to `errors.log`. No hook ever asks Claude to keep going, so a session cannot be trapped in a loop.
- Parallel sessions are safe. Each session writes its own log. The index is generated under a lock and replaced atomically, and can always be rebuilt from the files.
- Notes loaded back into context are framed as a record, not as instructions, and Claude is told to record only what was decided in conversation. This limits, but cannot fully rule out, a planted instruction in a web page or file being written into a state file and reloaded later.

## Cowork

The plugin is built to run in Cowork too, but as of October 6, 2026 Anthropic runs new Cowork tasks in the cloud on Pro, Max and Ultra plans, with no setting to keep them on your computer. A cloud task cannot reach `~/claude-context/`, and cloud sessions are out of scope for this plugin. Where a Cowork task does run locally (some Team and Enterprise setups), the hooks should run on the Mac itself, but this has not been tested. [docs/checklist.md](docs/checklist.md) has a two-minute check.

## Limits

- Claude Code caps hook output at 10,000 characters, so at most about 9,000 characters of index and state are loaded at session start. With many state files, the newest load in full and the rest are listed by path for Claude to read on demand.
- Recording decisions depends on Claude following the plugin's instructions. Capture, snapshots and summaries do not: they are scripts.
- Tool output in the raw log is truncated (1,500 characters per result). The snapshot holds the full transcript.
- Snapshots are never deleted automatically. A long session's snapshot can reach tens of megabytes.
- Claude Code deletes its own transcripts after 30 days by default (`cleanupPeriodDays`). Turns are captured as they happen, so this only matters for a session that had the plugin disabled.
- Subagent conversations are not logged in detail; the request and the final report are.

## Development

```bash
python3 -m unittest discover -s tests
```

```bash
claude --plugin-dir ./context-keeper
```

- `context-keeper/` is the plugin. `tests/` needs no model and no login. `probe/hook-probe/` is the proof-test plugin that records every hook firing. `evidence/run_evidence.py` drives a real CLI session and checks capture, the scoped approval and recall after compaction.
- Set `CLAUDE_CONTEXT_DIR` to point the store somewhere else, for tests.
- [docs/report.md](docs/report.md) covers what is proven, what is not, and how the design changed.

## License

MIT
