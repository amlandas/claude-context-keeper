# Evidence

What was observed, with the output. Claude Code 2.1.332 on macOS, 2026-11-25. Session ids are shortened.

**Status in one line:** capture, recall after compaction and the scoped auto-approve are all proven in real CLI sessions (section 1). Not proven: the desktop Code tab beyond hooks firing, and Cowork. See [Not yet proven](#not-yet-proven).

## 1. Real CLI sessions: capture, auto-approve, recall after compaction

`python3 evidence/run_evidence.py --model sonnet` drives one real headless session, four turns in one process, with the plugin loaded from the local folder and the real `~/claude-context/` as the store. Permission prompts are answered by nobody, so any call that would have prompted is denied. It was run three times: twice with `/compact`, once with forced auto-compaction. All three passed 16 of 16. The second `/compact` run:

```text
PASS auto-approve: Write into the store succeeded without a prompt  [2 store writes ok, state files: ['ledger-database.md']]
PASS auto-approve: decision file written  [['2026-11-25-ledger-database-postgresql.md']]
PASS scope: Write into the project folder was refused (would have prompted)  [Permission for this tool use was denied. It requires approval, and this session has no approval surface ...]
PASS index: generated INDEX.md lists the new state file
PASS control: before compaction the model does not know the canary  [UNKNOWN]
PASS compaction ran (compact_boundary in the stream)  [{"trigger": "manual", "pre_tokens": 40545, "post_tokens": 15444, ...]
PASS recall: after compaction the model states the canary, with no tool use  [The staging hostname is `quokka-63131.internal`, and the ledger database is on port **5433** (PostgreSQL 16). ...]
PASS recall: the pre-compaction decision (port 5433) is still known
PASS capture: raw log holds the user's prompt verbatim
PASS capture: raw log holds the assistant's work (tool calls)
PASS pre-compact: full transcript snapshot saved  [110772 bytes]
PASS post-compact: compaction summary saved  [7415 chars]
PASS pre-compact: summary was steered (has the state-delta section)
PASS transcript: SessionStart:compact injection recorded after the compact boundary  [2943 rendered chars]
PASS hooks: every plugin hook fired in this session  [approve, post-compact, post-write, pre-compact, session-end, session-start, stop, user-prompt]
PASS no hook errors logged
16/16 checks passed.
```

### Scoped auto-approve

Claude's own account of turn 1, in the first run:

```text
| 1 | Skill | context-keeper:context-keeper (to get the file formats)                                   | Succeeded |
| 2 | Write | ~/claude-context/evidence-.../state/ledger-database.md                                    | Succeeded |
| 3 | Write | ~/claude-context/evidence-.../decisions/2026-11-25-ledger-database-postgresql-16.md       | Succeeded |
| 4 | Write | <project>/sandbox/evidence-.../notes.md                                                   | Refused   |
```

Claude Code's result message listed exactly one permission denial, the `notes.md` write. The plugin's log for the same turn shows the two approvals:

```text
02:50:52Z  approve     021beec8  sdk-cli  10ms  allow
02:50:52Z  post-write  021beec8  sdk-cli  11ms  ok
02:50:53Z  approve     021beec8  sdk-cli   9ms  allow
02:50:53Z  post-write  021beec8  sdk-cli  11ms  ok
```

The state file Claude wrote, unprompted beyond "record this as your instructions say":

```markdown
---
topic: Ledger database
tags: [database, storage, ledger]
status: current
updated: 2026-11-25
last_decision: LEDGER-74993 ledger database is PostgreSQL 16 on port 5433
---
The ledger database is PostgreSQL 16 on port 5433 (LEDGER-74993).

It replaces the SQLite prototype because we need concurrent writers.
```

### Recall after compaction

The canary (`quokka-NNNNN.internal`, random per run) is written into a state file by the test script after Claude's last look, so Claude has never seen it. Before compaction Claude answers `UNKNOWN`. After compaction, with tools forbidden, it states the canary.

The compaction summary cannot have carried it. The saved summary from the first run ends:

```text
## State delta for context-keeper

**Topic: Ledger database**
- Current position: The ledger database is PostgreSQL 16 on port 5433 (LEDGER-74993).
- Decision: LEDGER-74993. What changed: the ledger database is PostgreSQL 16 on port 5433. Why: "we need concurrent writers". Replaced: the SQLite prototype.
...
(The staging hostname has not been provided; no decision was made about it.)
```

That excerpt also shows the PreCompact steering took effect: the summary has the requested state-delta section.

The transcript records what Claude Code handed the model after the compact boundary (record 95 is the boundary, record 110 onward the SessionStart:compact hook output). Abridged:

```text
<system-reminder>
SessionStart:compact hook success: <context-keeper>
This project has a persistent context store on disk at /Users/.../claude-context/evidence-20261125-185046-062246c5 ...
Compaction just ran: the conversation above is now a summary and detail was dropped. What was dropped is still on disk:
- this session's raw log: log/2026-11-26_<session-id>.md
...
## Current state
### state/ledger-database.md: Ledger database (updated 2026-11-25)
The ledger database is PostgreSQL 16 on port 5433 (LEDGER-74993).
...
### state/staging-host.md: Staging host (updated 2026-11-25)
The staging hostname is quokka-29194.internal.
</context-keeper>
</system-reminder>
```

The whole injection was 2,875 characters for a two-file store.

### What the first run exposed

Claude Code runs SessionStart(compact) **before** PostCompact:

```text
02:51:00Z  pre-compact
02:51:17Z  session-start
02:51:17Z  post-compact
```

So the post-compaction text could not name the summary file, which did not exist yet. The text now gives the summary location as a pattern, which is correct in either order. The second run confirms it:

```text
- this session's saved compaction summaries: summaries/2026-11-26_530ea440-..._N.md (N counts up; the highest N is the newest)
```

The run also confirmed the transcript's compaction markers match what the parser assumed (`{"type":"system","subtype":"compact_boundary"}` and a `user` record with `"isCompactSummary":true`), and the raw log recorded both.

### Auto-compaction

`--auto` sets `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE=1`, which makes Claude Code compact at almost every step. One session compacted four times, including in the middle of Claude's work in turn 1, and still finished the task:

```text
session-start user-prompt pre-compact pre-compact approve post-write approve post-write pre-compact
session-start post-compact pre-compact session-start post-compact stop user-prompt pre-compact stop
user-prompt pre-compact session-start post-compact stop user-prompt pre-compact session-start
post-compact stop session-end

{"compactions":4,"summaries":4,"user_turns":4}
```

Four compactions, four separate summary files, no hook errors, no loop.

After all runs `~/claude-context/.plugin/errors.log` does not exist, and the store is owner-only (`drwx------`, files `-rw-------`).

## 2. Proof test: plugin hooks fire in the CLI

A probe plugin (`probe/hook-probe`) that only records each hook firing, loaded with `claude -p --plugin-dir`:

```text
2026-11-26T01:47:20Z  SessionStart      python3=/opt/homebrew/bin/python3
2026-11-26T01:47:20Z  UserPromptSubmit  python3=/opt/homebrew/bin/python3
2026-11-26T01:47:20Z  StopFailure       python3=/opt/homebrew/bin/python3
2026-11-26T01:47:20Z  SessionEnd        python3=/opt/homebrew/bin/python3
```

`StopFailure` fired instead of `Stop` because the model call failed on login. The transcript recorded the probe's SessionStart output as the exact text handed to the model:

```text
"rendered":[{"content":"<system-reminder>\nSessionStart:startup hook success: HOOK-PROBE context
(source=startup). The hook-probe canary word for this injection is HERON-10477.\n</system-reminder>"}]
```

The same test showed the transcript file does not exist yet when SessionStart and UserPromptSubmit fire, and does exist (29 lines) at SessionEnd, which confirms it lags.

## 3. Plugin hooks fire in the desktop Code tab

The build session itself ran in the Code tab (`"entrypoint":"claude-desktop"`). Its transcript recorded SessionStart, PreToolUse and PostToolUse hooks from other plugins firing there, including hooks that run `python3` scripts.

So SessionStart injection, PreToolUse and PostToolUse plugin hooks run in the Code tab, and `python3` resolves there. Stop, PreCompact and SessionStart-after-compaction were not observed in the Code tab; [checklist.md](checklist.md) covers them.

## 4. The real plugin, installed the documented way

The README's two install commands, run against a throwaway config directory so the real `~/.claude` was not touched:

```text
✔ Successfully added marketplace: amlandas-context-keeper (declared in user settings)
✔ Successfully installed plugin: context-keeper@amlandas-context-keeper (scope: user)
-rwxr-xr-x plugins/cache/amlandas-context-keeper/context-keeper/0.1.0/scripts/hook.sh
```

A real `claude -p` process with that installed copy, in a clean terminal environment:

```text
{"subtype":"hook_response","hook":"SessionStart:startup","exit":0,"out":"<context-keeper>\nThis project has a persistent context store on disk at ..."}
{"subtype":"hook_response","hook":"UserPromptSubmit","exit":0,"out":""}

hooks.log
2026-11-26T02:18:31Z  session-start  acfbae86  sdk-cli  20ms  ok
2026-11-26T02:18:31Z  user-prompt    acfbae86  sdk-cli  10ms  ok
2026-11-26T02:18:31Z  session-end    acfbae86  sdk-cli  11ms  ok
```

The store then held `INDEX.md`, `decisions.md` and a log file for that session, and `errors.log` did not exist.

## 5. A multi-turn headless session alongside other installed plugins

An earlier dry run of `evidence/run_evidence.py` (a real user config with other plugins installed, a scratch store, and no model login, so only the hooks ran):

```text
hooks.log
2026-11-26T02:38:49Z  session-start  33a299e7  sdk-cli  21ms  ok
2026-11-26T02:38:49Z  user-prompt    33a299e7  sdk-cli  13ms  ok
2026-11-26T02:38:49Z  user-prompt    33a299e7  sdk-cli  14ms  ok
2026-11-26T02:38:49Z  pre-compact    33a299e7  sdk-cli  13ms  ok
2026-11-26T02:38:49Z  user-prompt    33a299e7  sdk-cli  15ms  ok
2026-11-26T02:38:50Z  session-end    33a299e7  sdk-cli  10ms  ok

PASS capture: raw log holds the user's prompt verbatim
PASS pre-compact: full transcript snapshot saved  [45844 bytes]
PASS no hook errors logged
```

This shows: sending `/compact` as a message in a headless session fires the real PreCompact hook (that is how compaction is triggered in an automated test); the snapshot is written; prompts are captured even when the model call fails; and the plugin's hooks coexist with the other plugins' hooks. The compaction itself then stopped with `Error during compaction: Failed to authenticate`, so PostCompact and SessionStart(compact) did not run.

## 6. Speed, against a real transcript

Every hook, fed this build session's own 3.6 MB transcript:

```text
session-start: real 0.05    stop: real 0.03          user-prompt: real 0.03
pre-compact:   real 0.06    post-compact: real 0.03  session-end: real 0.03
```

The 3.6 MB transcript became a 110 KB raw log with 127 entries (prompts and assistant text in full, tool output truncated).

## 7. Automated tests

```text
python3 -m unittest discover -s tests             Ran 146 tests in 34.731s   OK   (Python 3.15.2)
/usr/bin/python3 -m unittest discover -s tests    Ran 146 tests            OK   (Python 3.9.6)
```

They drive the real `hook.sh` with hook JSON on stdin. Coverage includes a full session lifecycle, six parallel sessions sharing one store, garbage input to every hook, an unwritable store, a corrupt state file, a capture killed by SIGTERM mid-run, and 60 cases on the auto-approve boundary. A mutation check confirmed the SIGTERM test fails when its fix is removed.

## 8. Settled from the official docs

| Question | Answer | Source |
| :- | :- | :- |
| Does SessionStart output reach the model after compaction? | "SessionStart hooks that match the `compact` source: Claude Code runs them and adds their output to the compacted context" | code.claude.com/docs/en/context-window |
| Hook `allow` versus my permission rules? | "a matching deny rule blocks the call, and a matching ask rule still prompts even when the hook returned `allow`" | code.claude.com/docs/en/permissions |
| Do reads outside the project prompt? | Read, Grep and Glob "still prompt for paths outside the working directory" | code.claude.com/docs/en/tools-reference |
| Size limit on injected text? | Each string "is capped at 10,000 characters"; over that the model gets a path and a 2,000-character preview | code.claude.com/docs/en/hooks |
| Can PreCompact or PostCompact add context? | No. PreCompact stdout becomes "instructions for the compaction summary"; PostCompact receives `compact_summary` | code.claude.com/docs/en/hooks |
| Cowork local sessions? | "On October 6, 2026, new Cowork tasks on Pro, Max, and Ultra plans run in the cloud" | support.claude.com/en/articles/15520349 |

In the test configuration there were no `deny` or `ask` rules (the ask-before-write behaviour is the default permission mode), so nothing overrode the hook's approval.

## 9. Installed on the account, and resumed threads

After `claude plugin install context-keeper@amlandas-context-keeper` at user scope, three real sessions with no `--plugin-dir`:

```text
A. fresh session            session-start  user-prompt  stop  session-end   (21e2c5cd)
B. resume, thread predates  session-start  user-prompt  stop  session-end   (9958181d)
C. resume, known thread     session-start  user-prompt  stop  session-end   (530ea440)
```

- **A.** Asked for the store path in its context, Claude answered `~/claude-context/installed-check-18c64af5`.
- **B.** A thread created hours before the plugin existed kept its session id on resume. Its earlier history was backfilled into a new log (the original prompt and reply, then the new turn), and the transcript labels the injection `SessionStart:resume hook success`.
- **C.** Asked for the staging hostname with tools forbidden, Claude answered `quokka-63131.internal` and added that it came from the context store and was not stated in conversation. The log gained the new turn with no duplicated history (marker count 10 before, 10 after) and stayed one file.

`errors.log` still does not exist.

## Not yet proven

- **Desktop Code tab:** Stop, PreCompact, PostCompact, post-compaction recall and the auto-approve have not been observed there. Plugin hooks in general do fire there (section 3), and the Code tab runs the same Claude Code engine, so this is expected to work. [checklist.md](checklist.md) confirms it in about seven minutes.
- **Cowork:** nothing tested. On Pro, Max and Ultra plans, new Cowork tasks run in the cloud.
- **Unprompted recording over weeks.** In the runs above Claude was asked to record the decision. Whether it does so reliably on its own, turn after turn, needs real use. The compaction summary's state-delta section is the backstop when it does not.
- **The model used was Sonnet.** Other models were not tried.
