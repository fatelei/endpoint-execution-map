---
name: endpoint-execution-map
description: Generate an interactive architecture overview from a project path, with module relationships, expandable source-backed call chains, and attached interface maps. Trace a specific API route, RPC, or other entry as an interactive execution map with source links, scenario walkthroughs, and on-demand module loading.
---

# Architecture and execution maps

Use the bundled renderers. They turn source-backed data into an interactive view and validate source paths against the checkout.

- **Project path or architecture request.** Read [Architecture overview](references/architecture-input.md). A project path alone is sufficient to start. Give the user the architecture viewer and its reusable input.
- **Specific interface or request path.** Follow the interface workflow below and read [Execution graph input](references/graph-input.md). An architecture overview can attach the resulting graph later.
- **Both.** Build the requested interface traces first and attach them to the owning modules in the overview. Reuse any compatible execution graph the user already has.

## Trace an interface

1. **Resolve the entry.** Match the method/path or RPC name to the actual registration and handler. Account for route prefixes, middleware, module enablement and dependency wiring. Verify significant code-index results in the checkout.
2. **Trace behavior.** Start with the main scenario. Follow consequential validation, state changes, transactions, external calls, publication/consumption boundaries and failure branches. Group by real module boundaries. Record a checkout file and line at each concrete step. Identify unresolved dispatch or a scope stop at the nearest known source. Reuse nodes for loops and shared functions.
3. **Record evidence.** Use `observed` only for the traversal directly recorded by a test, trace or reproduction. Use `static` for source-resolved connections and `unconfirmed` for unresolved targets or speculative ordering. Include the basis, and for runtime observations record the scenario and build revision. Show async publication and consumption across an explicit boundary.
4. **Build and verify.** Generate the HTML bundle with the execution renderer. Check the entry, a main scenario and a material branch, module navigation, and a source target. Report the working-tree snapshot and meaningful boundaries. If editor launch cannot be tested, verify the file/line separately and say what was checked.
