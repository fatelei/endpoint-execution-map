---
name: live-code-map-design
description: Publish concise implementation decisions and expected flows to a connected Live Code Map local viewer when the user requests live design notes.
---

# Share coding design with Live Code Map

Use this skill when explicitly requested. Run from within the connected project. Use `LIVE_CODE_MAP_PLUGIN` if it is set. In a desktop session, use the absolute plugin folder supplied by the user with the viewer connection.

When you reach a design decision, record the decision, its reason, and the expected flow. Update the note when those facts materially change. Use user-facing summaries and omit secrets, transcripts, and private reasoning.

```sh
python3 -B "/absolute/path/to/live-code-map/note.py" --decision 'Implementation decision' \
  --reason 'Reason it fits the task' --flow 'Entry → changed behavior → result'
```

Pass each value as a separate argument. Keep each under 400 characters. The viewer shows the latest design note alongside the independently computed static call changes.
