# Opt-In Project Planning Workspace

`jarvis/project_plan.py` adds an offline, opt-in local planning module designed for reviewable structured next actions, local source references, explicit manual approval before saving, and single-step rollback.

## Permission boundaries

- **Disabled by default:** `is_enabled(memory)` returns `False` until `set_enabled(memory, True)` is explicitly called.
- **Offline only:** Zero network requests, external connectors, or autonomous execution paths (`network_enabled: False`).
- **Staged proposals with expiry:** `stage_plan_update(...)` records a proposal with a 300-second default TTL and a plain-language diff summary without altering saved plans.
- **Mandatory manual confirmation:** `approve_plan_update(..., confirmed=True)` rejects unconfirmed, expired, or previously consumed proposal IDs.
- **Rollback:** Prior saved revisions are preserved in `project_plan_history` and restored by `rollback_plan_update(...)`.
- **Untrusted text & path guards:** Rejects control characters, prompt-injection phrases, and traversal/absolute paths in `source_refs`.

## Fictional demo and accessible review

- `fictional_demo_plan()` provides synthetic engineering tasks referencing [Architecture.md](Architecture.md), [Capabilities.md](Capabilities.md), and [Benchmarks.md](Benchmarks.md).
- `accessible_workflow_review(memory, project_name)` produces plain-language, screen-reader-friendly summaries stating workspace opt-in state, permission boundaries, revision numbers, pending proposals, structured next actions, and source citations.

## Verification

Tests live in `tests/test_project_plan_workspace.py` (excluded from source packages, referenced as code rather than a relative link).
