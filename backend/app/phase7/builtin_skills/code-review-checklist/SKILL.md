---
name: code-review-checklist
description: Security-first static code review checklist covering input validation, SSRF, workspace isolation, and credential redaction.
version: 1.0.0
author: jarvis-core
tags: [security, review, audit, owasp]
required_capabilities: []
user_invocable: true
---

# Security Code Review Checklist

1. **Path & File Safety:** Verify all file paths reject `..`, NTFS Alternate Data Streams (`:`), symlinks, and junctions.
2. **SSRF & Network Safety:** Verify outbound HTTP URLs reject private/loopback/metadata CIDRs unless explicitly allowlisted.
3. **Credential Hygiene:** Confirm API keys, OAuth tokens, and passwords never appear in logs, UI responses, or child environments.
4. **Privilege Containment:** Confirm subprocesses run inside AppContainer isolation and untrusted scripts stay disabled.
