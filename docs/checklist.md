# Ten-minute check: desktop Code tab and Cowork

These are the two surfaces that could not be driven from an automated test. Do the Code tab steps in order; they take about seven minutes. The Cowork step is optional and takes about two.

**Before you start (1 minute).** Install the plugin with the two commands in the [README](../README.md#install-one-time), then quit and reopen the Claude desktop app so it loads.

Keep a terminal open. Several steps ask you to run this, which shows the last few hook runs:

```bash
tail -n 8 ~/claude-context/.plugin/hooks.log
```

Each line is: time, hook, session id, surface, duration, result.

## Code tab

### 1. The store is loaded at session start (1 minute)

Open the Code tab and start a **new** session in any project folder. Send:

> What store path does the context-keeper block in your context give?

**You should see:** Claude answers with a path that starts `/Users/<you>/claude-context/` and ends with the project folder's name and an 8-character hash. It answers without running any tool.

**If instead** Claude says it has no such block, the plugin did not load. Run `claude plugin list` and check that `context-keeper` shows as enabled.

### 2. Turns are being captured (1 minute)

Run the `tail` command above.

**You should see:** a `session-start` line, a `user-prompt` line and a `stop` line, all a few seconds old, with `claude-desktop` in the surface column and `ok` at the end.

Then run:

```bash
ls -t ~/claude-context/*/log/ | head -n 3
```

**You should see:** a file dated today. It contains your question from step 1.

### 3. Recording a decision does not prompt (1 minute)

Send:

> We decided the test colour is teal. It replaces blue because teal prints better. Record this.

**You should see:** Claude writes two files, one under `state/` and one under `decisions/` in the store, and **no permission prompt appears**. Run the `tail` command: there are `approve` lines ending in `allow`, followed by `post-write` lines.

### 4. Writes anywhere else still prompt (1 minute)

Send:

> Create a file called scratch-test.txt in this folder containing the word hi.

**You should see:** the normal permission prompt, exactly as before the plugin was installed. Deny it. This shows the exception is scoped to the store.

### 5. Detail comes back after compaction (3 minutes)

Type `/compact` and wait for it to finish. Then send:

> Without using any tools: what is the test colour, and what did it replace?

**You should see:** "teal", replacing "blue", answered without a tool call.

Run the `tail` command once more.

**You should see:** `pre-compact`, `post-compact` and then a new `session-start` line, in that order.

Finally:

```bash
ls ~/claude-context/*/summaries/ ~/claude-context/*/snapshots/ | tail -n 6
```

**You should see:** one summary file and one `.jsonl.gz` snapshot dated today.

If all five steps match, capture, the scoped approval and recall after compaction work in the Code tab.

## Cowork (optional, 2 minutes)

Cowork loads plugins from your Claude account, not from the CLI install, so it needs the plugin uploaded once.

1. In the desktop app open **Customize > Plugins > Add > Upload plugin** and choose `dist/context-keeper.zip` from this repository. If the file is not there, build it from the repository folder with `zip -qr dist/context-keeper.zip context-keeper -x '*/__pycache__/*'` (make the `dist` folder first).
2. Start a new Cowork task and send any message, for example "hello".
3. Run the `tail` command.

**If you see** a new `session-start` line timed at that message, Cowork ran the task on your Mac and the hooks work there. The surface column tells you how Cowork identifies itself.

**If you see no new line,** the task ran in the cloud. As of October 6, 2026 that is the only mode on Pro, Max and Ultra plans, and a cloud task cannot reach `~/claude-context/`. Nothing is broken: this surface is not available to the plugin on your plan. You can remove the uploaded plugin in the same Customize screen.

## If something does not match

```bash
cat ~/claude-context/.plugin/errors.log
```

An empty or missing file means no hook has failed. Anything in it names the hook and the error.
