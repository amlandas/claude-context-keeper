# Report

Status on 2026-11-25. The plugin is built, tested, reviewed, and proven in real CLI sessions. The desktop Code tab is confirmed for hooks firing but not end to end, and Cowork was not testable (see [Cowork](#cowork)). Supporting output is in [evidence.md](evidence.md).

## What works

Proven in real CLI sessions (three runs, 16 of 16 checks each):

- **Scoped auto-approve.** Claude wrote a state file and a decision file into the store with no prompt. In the same turn a write into the project folder was refused, and it was the only permission denial Claude Code reported.
- **Recall after compaction.** A canary fact Claude had never seen was planted in a state file. Before compaction Claude answered UNKNOWN. After compaction, with tools forbidden, it stated the canary. The saved summary says the fact "has not been provided", so only the post-compaction injection can have supplied it. This held for `/compact` and for auto-compaction.
- **Capture.** The raw log held the prompt verbatim and the tool calls. The snapshot and the summary were saved.
- **Summary steering.** The compaction summary ended with the requested "State delta for context-keeper" section.
- **No loop under repeated compaction.** A session forced to compact four times, once mid-task, finished normally with four separate summaries and no hook errors.

Also proven in real CLI processes or by the automated tests:

- **Hooks fire** from the plugin in the CLI, both loaded from a folder and installed through the marketplace commands. Plugin hooks also fire in the desktop Code tab (seen for SessionStart, PreToolUse and PostToolUse plugin hooks).
- **Capture.** Prompts are copied from the transcript into a per-session raw log, including when the model call fails. A 3.6 MB real transcript became a 110 KB log.
- **Recall text is delivered.** Claude Code accepted the SessionStart output and recorded it as the text handed to the model.
- **PreCompact fires on `/compact`** in a headless session, and the transcript snapshot is written.
- **The auto-approve boundary** returns `allow` only inside the session's own project folder and is silent everywhere else, across 60 test cases.
- **Hooks never break a session.** Every hook exits 0 on garbage input, a missing transcript, an unwritable store and a corrupt state file, and stops itself before its timeout.
- **Parallel sessions do not corrupt the store.** Six sessions on one store produced six intact logs and a complete index.
- **Speed.** 30 to 60 ms per hook on a real transcript.
- **Install.** The two README commands work against the GitHub repo.

146 automated tests pass on Python 3.15 and on the system Python 3.9.

## What is unproven

| Item | Why | What settles it |
| :- | :- | :- |
| Stop, compaction hooks, recall and auto-approve in the Code tab | Cannot be driven from here. Plugin hooks do fire there. | [checklist.md](checklist.md), about 7 minutes |
| Anything in Cowork | New tasks run in the cloud on paid plans | Nothing to do; see below |
| Claude records decisions unprompted, reliably, over weeks | In the evidence runs it was asked to record | Watch `state/` fill in over the first few sessions |
| Models other than Sonnet | Not tried | Use it |

## Cowork

As of October 6, 2026, Anthropic runs new Cowork tasks in the cloud on Pro, Max and Ultra plans, with no setting to keep them local. A cloud task cannot reach `~/claude-context/`, and cloud sessions were out of scope. So this surface is not available to the plugin on those plans. No workaround was built: the only one available (connecting the folder to each cloud task) would put you back in the loop.

Where Cowork does run locally, the docs say Claude Code runs on the Mac itself and macOS bug reports show plugin hooks firing there, so it should work. That is untested. The February 2026 bug report about hooks not firing was Windows-only.

## What changed from the design, and why

1. **INDEX.md and decisions.md are generated, not hand-edited.** The source of truth is front matter in each state file and one small file per decision. A script rebuilds both under a lock with an atomic replace. Reason: a shared file that Claude edits is a lost-update problem under parallel sessions, and Claude can forget to update an index. A generated one cannot be forgotten or corrupted, and editing a decision log would mean re-reading a growing file every time.
2. **The compaction summary is the main distillate.** PreCompact cannot add context, but its output steers the summary, and PostCompact receives the summary. So a script asks the summary to end with a per-topic "state delta" and saves the summary to disk. This costs no extra model call and does not depend on Claude remembering. This answers most of the open distillation question.
3. **Between compactions, distillation is a nudge, never a block.** Claude is told at session start to record decisions as they happen. If 8 user turns pass with no state write, a one-paragraph reminder rides along with the next prompt, backing off to 16, 32 and 64 turns. No hook ever returns `block`, so a session cannot be trapped in a loop. Cost: about 100 tokens per reminder.
4. **The permission exception also covers reads, and is narrower for writes.** Claude Code prompts for reads outside the project folder too, so recall would have prompted you; Read, Grep and Glob inside the project's store folder are approved. Writes are limited to `.md` files in `state/` and `decisions/` of the current session's own project. The raw log, snapshots and other projects are not covered.
5. **Capture runs on more events than Stop.** The transcript lags, so the last reply of a turn may not be on disk at Stop. Capture is offset-based and idempotent, and also runs at the next prompt, at compaction, at session end and at the next session start, which also sweeps up sessions that crashed.
6. **Snapshots are gzipped, one per session.** The transcript is append-only, so a later snapshot is a superset of an earlier one.
7. **Projects are keyed by folder name plus a hash,** and git worktrees map to their main checkout, because the desktop app runs sessions in worktrees.

## What the real sessions changed

Claude Code runs SessionStart(compact) before PostCompact, so the summary file does not exist yet when the post-compaction text is built. The first real run showed that text missing its pointer to the summary. It now gives the location as a pattern, which is right in either order. Nothing else needed changing: the transcript's compaction markers matched the parser.

## What the independent review found

A fresh reviewer that did not write the code found 11 issues; all the substantive ones are fixed, each with a regression test. The serious ones were in the permission boundary: a symlink pointing into the store could earn an approval for a path outside it, hard links were approved, and a Glob pattern could list files elsewhere. The boundary now fails closed. It also found that a capture killed mid-run duplicated log entries, that one compaction summary could overwrite another, and that the 9,000-character cap miscounted emoji. It could not make any hook break, block or loop a session, or corrupt the store under concurrency.

## Known limits

- **Planted instructions.** State files are reloaded into later sessions. A malicious web page or file could try to get Claude to write an instruction into one. Mitigations: Claude is told to record only what was decided in conversation, reloaded notes are framed as a record rather than instructions, and the exception is scoped to one project. This reduces the risk; it does not remove it.
- **Residual gap in the boundary.** A Grep over a store folder would read a hard-linked file planted inside it. Planting one needs a Bash call, which prompts you.
- **SIGKILL** during a capture can still duplicate one batch of log entries. SIGTERM and timeouts cannot.
- **About 9,000 characters** of index and state load at session start. Beyond that, the newest state loads and the rest is listed for Claude to read on demand.
- **Snapshots are never pruned.** Expect tens of megabytes for a very long session.
- **The raw log is plain text** and holds anything you paste, including secrets. It is owner-only on disk and never leaves the Mac.
- **Every rebuild scans all session files.** Fine for hundreds of sessions; worth revisiting at thousands.
- **Version pinning.** The plugin declares version 0.1.0, so an update reaches an installed copy only when that number changes.
