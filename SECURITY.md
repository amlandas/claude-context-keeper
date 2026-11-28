# Security policy

context-keeper runs hook scripts on your machine and stores what you type in `~/claude-context/`, so security reports are welcome.

## Reporting a vulnerability

Please report it privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability**. Do not open a public issue for a security problem.

Useful details:

- what an attacker can do, and what they need first (for example, a crafted file in a project, or a web page Claude reads);
- the steps or a small proof of concept;
- the Claude Code version and macOS version you used.

## Scope

In scope: the plugin in `context-keeper/`, in particular the `PreToolUse` auto-approve boundary (`scripts/ctxkeeper/approve.py`), the file permissions of the store, and anything that lets stored notes act as instructions.

Out of scope: Claude Code itself (report those to Anthropic), and the test and evidence tooling in `tests/`, `evidence/` and `probe/`, which is not installed with the plugin.

## Supported versions

Only the latest commit on `main` is supported.
