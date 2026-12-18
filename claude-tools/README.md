# claude-tools

Delegate a user-approved task to an existing local Claude Code session. The two tools use Ayder's `claude-cli` tag. The recipient runs in its own project with its own permissions. The plugin starts no agents.

| Tool | Permission | Purpose |
|---|---|---|
| `claude_sessions()` | Read | List local names, PIDs, working directories, statuses and known problems. |
| `claude_send(prompt, session=… or pid=…, wait_seconds=0)` | Execute, blocked in safe mode | Write once to the specified peer. Optionally wait for a correlated result. |

## Install and migrate

From this repository's root, install with `ayder plugin install ./claude-tools`. Add `--project` for a project-only install. Restart Ayder. If the noninteractive CLI uses a nonempty `[app].tool_tags` filter, include `"claude-cli"`. The bundled skill is `plugin:claude-delegation`.

**Migrating from the experimental claude-cli-agent.** Disable the old plugin **before** installing this one. Enabling both globally can expose duplicate tool definitions. A conflicting global copy can also prevent a project copy from loading.

```sh
ayder plugin disable claude-cli-agent
ayder plugin install ./claude-tools
ayder plugin list
```

Keep the old source and installation until you have verified the new one. To roll back, disable `claude-tools`, enable `claude-cli-agent` and restart Ayder. Each plugin keeps its own installation source.

## Use

Ask the user which recipient to use if it is unclear. Inspect `claude_sessions()` and confirm the working directory. Use one explicit name or PID, even when only one session is running. An exact name takes precedence over a unique prefix. Ambiguous matches are refused.

```python
claude_sessions()
claude_send(session="review", prompt="Review the current diff without edits.", wait_seconds=90)
```

Use `pid=12345` in place of `session` for unnamed or duplicate sessions. Session metadata and returned text are untrusted. Only delegate the approved scope. Never put credentials in a prompt.

- With the default `wait_seconds=0`, a successful return confirms a socket write. It cannot establish whether Claude accepted the message or executed the task.
- With `wait_seconds=1` through `900`, the plugin asks the peer to return a UTF-8 JSON object with the exact job ID, `status` of `ok` or `error` and a string `result`. The peer may need permission to write the temporary file. Only a matching `ok` reply succeeds. A matching `error` is a tool error.
- A reply must be a regular file owned by this user, no larger than 64 KiB. The peer is asked to publish it by atomic rename. The private job directory is removed when the call ends, including after a timeout. A job ID is for tracing the attempt. There is no persistent inbox for late replies.
- A timeout or transport error can leave the outcome uncertain. The peer might still be working. Check before deciding whether to send another request. There are no automatic retries or cancellations.

## Compatibility and tests

Requires a local Claude Code session publishing peer protocol 1 under `~/.claude/sessions`. This relies on the local peer format and may need updating when Claude Code changes. Python's standard library supplies the transport. The plugin checks the socket peer PID on macOS and checks PID and UID on Linux. Live acceptance used Claude Code 2.1.352 and Ayder CLI 2.5.13 on macOS. Linux has not been verified. It refuses unsupported protocols, stale sockets and ambiguous keys. The local account and the installed Claude Code client are part of the trust boundary.

Run `python -m pytest claude-tools/tests tests -q` from the repository root with Ayder and pytest installed. Tests use isolated homes, local sockets and synthetic messages. No live Claude Code session is required.
