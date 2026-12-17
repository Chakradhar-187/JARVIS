---
name: workspace-summary
description: Analyze workspace structure, dependencies, and TypeScript/Node configuration without executing untrusted scripts.
version: 1.0.0
author: jarvis-core
tags: [workspace, analysis, audit, typescript, node]
required_capabilities: []
user_invocable: true
---

# Workspace Summary Skill

When asked to inspect or summarize a workspace cleanly:
1. List top-level directories and source layout (`backend/`, `frontend/`, `package.json`, `tsconfig.json`).
2. Verify whether TypeScript/Node modules compile inside Zero-Capability Windows AppContainer (`node ./node_modules/typescript/bin/tsc`).
3. Report key dependencies, entrypoints, database schemas, and any missing verification checks concisely without fabricating files.
