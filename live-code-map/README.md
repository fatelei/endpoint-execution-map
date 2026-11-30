# Live Code Map

Live Code Map is a local viewer for understanding code and following coding-agent edits as they happen. Start with your repository's module dependencies, open a file, and explore a function's call sites, direct callees, and control flow. When a file is saved, open the diff in the same view and jump to the relevant line in Zed.

The activity feed distinguishes an agent tool starting or returning from a file actually being saved. An agent can also publish a design note with its decision, reasoning, and expected flow. The **Design** tab presents that note in its original language alongside the call changes detected in the source.

## Open from Codex

Install or update the local marketplace plugin using [the Codex CLI steps](#codex-cli), then start a new Codex session in the repository. Invoke the bundled skill with **`$live-code-map`**. You can also include a project path, for example `$live-code-map open ~/github/DeepTutor`.

Codex runs the bundled launcher through uv. It starts or reuses a loopback viewer and opens **Modules** in the Codex browser when the desktop browser tool is available. Other sessions open the default browser. The launcher prints the exact URL for direct access.

The launcher supports macOS and Linux. It keeps a private event log and the latest comparisons for up to 32 changed files under `~/.local/state/live-code-map/workspaces/`. The viewer continues to observe saves while the browser is closed. When the process ends, invoking the skill again restores that workspace's recent activity, latest design note, and saved comparisons. Each Git worktree has its own history. Keep the Codex hooks enabled and approved to capture agent tool events.

To use the same launcher from a terminal, run it from the project root with the extracted package path.

```sh
uv run --no-project --python '>=3.10' "$LIVE_CODE_MAP_PLUGIN/launch.py"
```

Pass `--no-open` to print the URL without opening a browser. The basic viewer command below is also available when you want to choose the port or event-log path yourself.

### Enable automatic opening for one project

Open the managed viewer once, choose a client in **Auto-open client**, and turn on its adjacent switch. The setting applies to that client in that project or Git worktree. You can also configure it with the launcher from the project root.

```sh
uv run --no-project --python '>=3.10' "$LIVE_CODE_MAP_PLUGIN/launch.py" --client codex --auto-open on
```

Use `--auto-open off` to disable automatic opening or `--auto-open status` to check the setting. The client accepts `codex`, `claude`, `zcode`, or `opencode`. A supported session-start hook starts or reuses the viewer through uv and opens the system browser. OpenCode uses its session-created event. In Codex, the trusted `SessionStart` hook handles a new or resumed session. Selecting a project or clicking an already-running chat by itself is outside that lifecycle. [Codex Hook documentation](https://learn.chatgpt.com/docs/hooks)

Once the page is open, Codex edits refresh it on the next scan after the file is saved. The activity feed can show tool events before a save. The diff and changed-file marker appear once the viewer has observed a comparable on-disk change.

## Try the demo

Open [index.html](./index.html) in a browser and click **Next demo step** three times. The order-service example shows an agent edit, a file save, and a new call to `publish_reserved()`. Open **Code Canvas** to inspect the new call, then select **Changed** for the diff or **Design** for the agent's explanation.

The demo runs from the HTML file. The live viewer runs with [uv](https://docs.astral.sh/uv/getting-started/installation/) and Python 3.10 or later. Zed and its CLI are optional and enable **Open in Zed**. The interface defaults to English. Use the language menu to switch to Chinese and retain your preference on that browser origin.

## Open a local project

Run this command from the project root. Replace the example path with the folder containing this README and `live.py`.

```sh
export LIVE_CODE_MAP_PLUGIN="/absolute/path/to/live-code-map"
uv run --no-project --python '>=3.10' "$LIVE_CODE_MAP_PLUGIN/live.py" "$(pwd -P)" --port 0
```

Open the URL printed in the terminal and leave the server running while you work. Port `0` chooses an available local port. The viewer uses Python's standard library, and `--no-project` keeps uv from loading or syncing the repository's Python project. The viewer takes its initial file snapshots at startup, so start it before making changes you want to compare. This setup works with edits from any client that saves to the same local working tree.

| View | What you can do |
| --- | --- |
| **Modules** | Start with the 20 strongest module links, reveal all links, or select a module to focus on its imports and dependents. Open a file to browse its functions and import sites. |
| **Code Canvas** | Read short source previews on function cards. Follow a callee, open a call site, or select **Changed** to inspect a saved diff. |
| **Call Graph** | Follow direct calls and drill into each resolved function. |
| **Sequence** | Read calls in source order along file lifelines. Same-file calls use loop arrows. Expand unresolved call sites as needed. |
| **Flow** | Follow conditions, loops, and explicit returns or raises. Select a step to highlight its source line. |
| **Diff and Design** | Switch between the whole-turn comparison and the latest observed save. Open the Design tab for the latest design note and static call changes. |

The graphs use static Python analysis. Sequence shows call sites in source order, while runtime branching, repetition, and dispatch depend on the actual inputs and execution. Files in other supported text formats can still be indexed, opened, and compared. Code Canvas draws inspiration from [CodeCanvas](https://www.codecanvas.app/docs/getting-started/introduction).

### Review a turn and its endpoint impact

With agent hooks connected, **Agent turns** shows the prompt preview, timestamps, events, design notes, and per-file diff for each recent turn. Filter by session or select a turn to keep it open while the viewer follows new work. The managed viewer retains up to 12 completed turns within its local history budget. Unfinished turns are tracked while the viewer runs.

Prompt previews contain up to 160 characters of prompt text in the private local event log and history. Set `LIVE_CODE_MAP_CAPTURE_PROMPTS=0` in the agent process environment to disable previews while keeping turn boundaries. When one turn is active, `note.py` attaches a note to it. With multiple concurrent turns, use `--client codex --session HASH` with the client name and session hash in the timeline.

Save the endpoint-execution-map input as `.live-code-map/architecture.json` or `.live-code-map/graph.json` in the checkout. The managed viewer loads these automatically. A standalone viewer also accepts `--architecture /path/to/map.json` for either format. Architecture files can reference graph JSON inside their own directory. Open a chain to see all its steps. A selected turn highlights steps whose source falls in a changed Python function or on changed baseline lines, and marks steps in resolved upstream Python callers separately. Generate the map from the checkout revision used as the comparison base because source line numbers are revision-specific.

Path-bearing edit hooks assign files to a turn. With one active turn, observed saves following a shell-tool event can also be associated with that turn. File contents still come from the watcher, so overlapping edits to the same file or multiple turns that finish between polls can make boundaries ambiguous.

### Walk through DeepTutor

From DeepTutor's root, use `--entry` to start on its WebSocket function.

```sh
uv run --no-project --python '>=3.10' "$LIVE_CODE_MAP_PLUGIN/live.py" "$(pwd -P)" \
  --entry 'deeptutor/api/routers/unified_ws.py::unified_websocket' --port 0
```

In **Modules**, select `deeptutor/api`, open `routers/unified_ws.py`, and select `unified_websocket`. Open **Sequence** to find the authentication call. Select its line number for the call site or its arrow label for the definition in `routers/auth.py`. Then switch to **Flow** to see the branch that returns on authentication failure. You can also append `?view=canvas` or `?view=sequence` to the viewer URL to open that view directly.

## Connect an agent

| Client | What appears in Activity |
| --- | --- |
| **Codex CLI** | Codex hook events and file saves |
| **Claude Code** | Claude Code hook events and file saves |
| **ZCode** | ZCode hook events and file saves |
| **OpenCode 1.2.x** | Tool callbacks, session events, and file saves |
| **GitHub Copilot CLI or VS Code** | Local file saves, including saved Agent edits and accepted inline suggestions |

### Start a viewer with an event log

For Codex, Claude Code, ZCode, or OpenCode, run this from the project root after setting `LIVE_CODE_MAP_PLUGIN` as shown above. The viewer runs through uv. The bundled agent hooks invoke `python3` from the agent process's `PATH` to record events.

```sh
export LIVE_CODE_MAP_ROOT="$(pwd -P)"
export LIVE_CODE_MAP_EVENTS="$(mktemp /tmp/live-code-map.XXXXXXXX)"

uv run --no-project --python '>=3.10' "$LIVE_CODE_MAP_PLUGIN/live.py" "$LIVE_CODE_MAP_ROOT" \
  --events "$LIVE_CODE_MAP_EVENTS" --port 0 &
```

Open the printed URL, then start your CLI agent from the same terminal so it inherits these variables. For a macOS or Linux desktop agent launched from its icon, add `--desktop-hooks` to the viewer command and open a fresh agent session for the same project. That option creates a per-project connection that lasts while the viewer is running.

### Codex desktop and CLI

Register the bundled local marketplace once and install the plugin.

```sh
codex plugin marketplace add "$LIVE_CODE_MAP_PLUGIN"
codex plugin add live-code-map@live-code-map-local
```

Open Codex and review the hooks from **Live Code Map** before starting a session.

- **Desktop** — Open **Settings → Hooks**, or choose **Review hooks** in the chat composer when it appears. Find the entries from **Live Code Map**, review them, and mark them as trusted.
- **CLI** — Start `codex` in your project and enter `/hooks`. Review and trust the entries from **Live Code Map**.

Codex skips hooks until you trust them. If an update changes a bundled hook or script, review the updated hooks again. The `SessionStart` hook opens the viewer for projects with [automatic opening enabled](#enable-automatic-opening-for-one-project). After trusting it, start a fresh session in the project and send a message to trigger startup. Keep the viewer open and save a source file to see the diff appear in **Diff**. [Codex hook trust documentation](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks)

### Claude Code

Load the plugin for the current session.

```sh
claude --plugin-dir "$LIVE_CODE_MAP_PLUGIN"
```

### ZCode

Add the extracted `live-code-map` folder as a local marketplace under **Personal**. Install and enable **Live Code Map** in that marketplace. Open the project's **Hooks** settings to confirm that the plugin is listed, then create a fresh session in the project. Use the desktop connection option above if you launch ZCode from its app icon. [ZCode plugin guide](https://zcode.z.ai/en/docs/plugin) · [ZCode hooks guide](https://zcode.z.ai/en/docs/hooks)

### OpenCode

For OpenCode 1.2.x, merge these entries into your project's `opencode.json` or `opencode.jsonc`. Use the absolute path to your extracted package and keep your existing plugin and skill entries.

```json
{
  "plugin": ["file:///absolute/path/to/live-code-map/opencode/plugin.mjs"],
  "skills": {"paths": ["/absolute/path/to/live-code-map/skills"]}
}
```

Restart OpenCode from the terminal that is connected to the viewer. **Tool returned** and **Session idle** are separate events. [OpenCode plugin guide](https://opencode.ai/docs/plugins/)

### GitHub Copilot

Use [the local project command](#open-a-local-project) with your Copilot workspace as the project root. In Copilot CLI or VS Code, edit that same local working tree and save the file. In Live Code Map, select **Activity → File saves**, then click the changed file to open **Diff**. You can follow a changed Python function through the same graph views and open its source in Zed.

Copilot uses file monitoring. The feed reports **File saved** as a workspace event. Copilot-specific tool attribution would require a separate hook adapter. This setup works with the basic viewer command and uses the file system as its event source.

## Add a design note

Ask a connected agent to use the bundled `live-code-map-design` skill, or publish a note from the connected terminal.

```sh
uv run --no-project --python '>=3.10' "$LIVE_CODE_MAP_PLUGIN/note.py" \
  --decision 'Normalize the search term before filtering' \
  --reason 'Pasted queries can contain leading or trailing spaces' \
  --flow 'Read the search option → trim whitespace → filter the list'
```

The **Design** tab shows the most recent note and the call expressions added or removed from the selected function. The example captures the intent of the DeepTutor search edit. **Diff** shows the implementation change from `search.casefold()` to `search.strip().casefold()`.

## Troubleshooting

| What you see | What to check |
| --- | --- |
| The local URL is unavailable | Check that the viewer process is still running and use the URL printed by that instance. A new launch with `--port 0` may select a different port. |
| File saves appear but agent events are missing | Check the event-log settings and plugin enablement. Start a fresh agent session in the same working tree and review any hook trust prompt. File saves are the expected signal for Copilot. |
| Diff is waiting for a comparable save | Save a change to a supported text file after startup. Diff compares observed snapshots, subject to file-size and snapshot limits. Rapid successive saves can be combined into one observed change. The one-command launcher restores comparisons it recorded previously. |
| A call is unresolved | Open its source line. Dynamic dispatch and calls that the Python index cannot resolve remain visible as unresolved sites. |

The viewer binds to `127.0.0.1`. Hook logs contain event types, tool phases, relative paths, and shortened session hashes. Design notes enter the log when you or the agent explicitly publish them. Saved comparisons contain bounded before-and-after file contents. Delete the relevant per-worktree state directory after stopping the viewer if you want to remove that history. For the manual setup, remove your temporary event log when you no longer need it.
