---
name: live-code-map
description: Launch or reopen the Live Code Map dashboard for the current repository or a local project the user names.
---

# Open the local dashboard

When asked to open Live Code Map, use the bundled launcher. Find the package root two directories above this skill directory, where `launch.py` lives. Run the command from the requested project. If the user gives a path, pass it explicitly.

```sh
uv run --no-project --python '>=3.10' /absolute/package/path/launch.py /absolute/project/path --no-open
```

Omit the project argument to use the current Git root or current directory. When the Codex desktop tool `open_in_codex` is available, run with `--no-open` and open the printed URL using the browser target in the current chat. In other sessions, omit `--no-open` so the launcher opens the default browser. Keep `--no-open` if the user only wants a URL. Report the exact URL it prints.

The launcher writes project history under the current user's local state directory and binds the viewer to loopback. Shell execution may need permission to start the local server or open the browser. Agent events require the client's Live Code Map hooks to be enabled and trusted.

If the user asks to enable, disable, or check automatic opening for a project, pass `--auto-open on`, `--auto-open off`, or `--auto-open status` with that project's path. Choose the requested client using `--client codex`, `--client claude`, `--client zcode`, or `--client opencode`. Codex is the default. The viewer opens on a supported session-start event. Selecting a project in the Codex sidebar is separate from starting a Codex session.
