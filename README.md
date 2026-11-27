# Endpoint Execution Map

An Agent Skill for understanding a codebase through interactive, source-linked diagrams. Give your agent a project path for a module overview, or an API route or RPC name for a step-by-step execution map.

- **Project overview.** Browse major dependencies, zoom the canvas, and trace a module's upstream or downstream relationships. Expand a module to see representative call chains and source locations.
- **Interface walkthrough.** Step through scenarios with separate labels for source-confirmed, observed, and unconfirmed behavior. The viewer loads module pages on demand.
- **Attached traces.** Add execution-map JSON or an existing compatible HTML bundle to one or more overview modules.

## Use the skill

Keep this repository's `SKILL.md`, `assets/`, `references/`, and `scripts/` together in a skill directory named `endpoint-execution-map`. For example, use `~/.agents/skills/endpoint-execution-map` for Zed Agent or `~/.codex/skills/endpoint-execution-map` for Codex.

Ask your agent:

> Use endpoint-execution-map to map the current project, then trace POST /orders and attach the trace to the owning modules.

The renderers use Python 3.9 or later and produce local HTML. Open the generated `index.html` with its companion files. Source links target desktop VS Code, and the node details show file paths and line numbers.

See [the skill workflow](SKILL.md), [the overview input format](references/architecture-input.md), and [the execution graph input format](references/graph-input.md).

## Live Code Map plugin

[Live Code Map](live-code-map/README.md) is the companion plugin for following agent activity and file diffs as they happen. It supports Codex, Claude Code, ZCode, and OpenCode. The plugin guide covers installation, hook trust, and per-project automatic opening.
