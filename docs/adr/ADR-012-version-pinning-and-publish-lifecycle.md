# ADR-012

## Title

Version Pinning and Draft/Publish Lifecycle on WorkflowSnapshot

## Status

Accepted - implemented on `develop` (closes remaining brief Phase 1 versioning scope); recorded on 2027-01-01.

Builds on:

- [ADR-004 - RBAC, Identity, and Workflow Snapshots](ADR-004-rbac-identity-and-workflow-snapshots.md)
- [ADR-005 - MVP Execution Engine and SPA Frontend Integration](ADR-005-mvp-execution-engine-and-spa.md)
- [ADR-008 - Celery and Redis Async Executions](ADR-008-celery-redis-async-executions.md)
- [ADR-011 - Backend-Authoritative Workflow Graph Validation](ADR-011-workflow-graph-validation.md)

Updates a detail of ADR-011: `_run` now re-validates the run's pinned `graph_snapshot`, not a mutable live draft (legacy rows with empty `graph_snapshot` still fall back to the live graph).

## Context

`WorkflowSnapshot` (ADR-004) already stored immutable, numbered graph copies with a per-workflow unique `version`, `graph` JSON, and atomic restore into the live draft. However, three gaps remained relative to the build brief's draft/published lifecycle and Level A dependability requirements:

1. **Runs read mutable draft tables at execution time.** `trigger_manual` and Celery `run_execution` loaded live `WorkflowNode` / `WorkflowEdge` rows. Between enqueue and worker pickup (or between retries in the future), an editor saving the draft could silently change what the worker executes — a classic time-of-check/time-of-use race. Deleting or replacing draft nodes also left runs executing a different graph than the user clicked Run on.
2. **No distinction between checkpoint and published version.** Any snapshot was just a manual checkpoint. Nothing marked which snapshot, if any, was the currently published version of the workflow.
3. **Runs were not traceable to a version.** Execution history had no link to a snapshot or frozen graph, so after editing the draft you could not tell which version produced a given result. This would make retrying failed runs (brief Phase 3) unsafe.

## Decision

Reuse `WorkflowSnapshot` as the immutable version store rather than introducing a parallel `WorkflowVersion` table.

1. **Schema additions (additive, non-destructive migrations).**
   - `Workflow`:
     - `is_active` (`BooleanField`, default `True`) — lifecycle gate for new runs.
     - `active_snapshot` (`ForeignKey` to `WorkflowSnapshot`, `null=True`, `on_delete=SET_NULL`, `related_name="active_for_workflows"`) — pointer to the currently published version.
   - `WorkflowSnapshot`:
     - `schema_version` (`PositiveSmallIntegerField`, default `1`) — graph schema version alongside the existing monotonic per-workflow `version` (`UniqueConstraint(workflow, version)`).
   - `WorkflowExecution`:
     - `workflow_snapshot` (`ForeignKey` to `WorkflowSnapshot`, `null=True`, `on_delete=SET_NULL`, `related_name="executions"`) — set when run from a snapshot version; `NULL` for draft runs and legacy rows.
     - `graph_snapshot` (`JSONField`, default `dict`) — full frozen `{"nodes": [...], "edges": [...]}` copy captured at trigger time.
     - `schema_version` (`PositiveSmallIntegerField`, default `1`).

2. **Lifecycle semantics.**
   - **Draft** = live `Workflow` metadata + `WorkflowNode` / `WorkflowEdge` tables edited by graph save (`PUT .../graph/`). Saving a draft never touches snapshots or `active_snapshot`.
   - **Checkpoint** (`POST .../snapshots/`, `WorkflowService.create_snapshot`) = validates the saved draft graph with `validate_graph` and creates the next numbered immutable `WorkflowSnapshot` without changing `active_snapshot`.
   - **Publish** (`POST .../workflows/{id}/publish/`, `WorkflowService.publish_workflow`, owner/admin only):
     - Inside one `transaction.atomic` block, locks the `Workflow` row via `select_for_update()` (without outer `select_related` joins so Postgres never tries to lock nullable side of outer joins).
     - Validates the saved draft graph with `validate_graph` and requires at least one node (`InvalidWorkflowOperation` → HTTP 400 otherwise; no snapshot row created, `active_snapshot` unchanged).
     - Creates `WorkflowSnapshot` with `version = Max(version) + 1` and `schema_version = 1`, then sets `workflow.active_snapshot` to it.
     - The workflow row lock serializes concurrent publishes/checkpoints for the same workflow so two callers cannot compute the same `Max(version) + 1` (the DB unique constraint remains the hard backstop).
   - **Activate / Deactivate** (`POST .../activate/`, `POST .../deactivate/`, owner/admin only) toggle `is_active`:
     - Inactive workflows reject **new** manual triggers with `InvalidExecutionRequest` (HTTP 400) for both draft and snapshot runs.
     - Deactivation never cancels or alters runs already `queued` or `running`; they still execute their pinned `graph_snapshot` to completion. Deactivation preserves `active_snapshot` and version history; re-activating restores the same published version.
   - **Restore** (`restore_snapshot`) continues to copy a snapshot's graph and metadata into the mutable draft atomically. It never mutates the snapshot itself and does **not** change `active_snapshot` — restoring an old version into draft only changes production runs after an explicit Publish.

3. **Pin every run to a frozen graph at trigger time.**
   - `ExecutionService.trigger_manual` accepts optional `snapshot_id`:
     - `snapshot_id` omitted/`null` → **draft run**: serializes current draft nodes/edges (`serialize_graph`), validates them, stores `workflow_snapshot=None` and the frozen copy in `graph_snapshot`.
     - `snapshot_id` provided → **version run**: fetches `WorkflowSnapshot` scoped to both `pk=snapshot_id` and `workflow` (cross-workflow IDs raise `ExecutionNotFound` → HTTP 404), deep-copies `snapshot.graph` into `graph_snapshot`, sets `workflow_snapshot` FK and `schema_version` from the snapshot, and validates the graph.
   - Common pre-trigger checks for both modes: organization membership + role (`owner`/`admin` to run), `workflow.is_active`, non-empty nodes, `validate_graph`, and (for async non-eager runs) Redis broker preflight before creating a `WorkflowExecution` row (HTTP 503 with zero rows on broker outage, as in ADR-008).
   - Both sync execution (`trigger_manual` → `_run`) and Celery worker execution (`run_execution` → `_run`) build their node/edge list via `_materialize_run_graph(execution)` from `execution.graph_snapshot` — never from mutable `WorkflowNode`/`WorkflowEdge` tables (except legacy fallback below).
   - `_run` keeps the atomic `queued -> running` claim and `_validate_execution_graph` preflight, now validating the materialized pinned graph. Draft edits, publishing `v{n+1}`, or even deleting draft nodes after enqueue cannot change what a queued run executes.
   - `NodeExecution.node` FK is resolved from live draft nodes still present at run time (or `NULL` if that node ID was deleted from the draft), while `node_id_snapshot`, `node_type`, and `node_name` always record the pinned identity.

4. **API and UI contract.**
   - `WorkflowSerializer` exposes `is_active` and `active_snapshot_id`; `WorkflowSnapshotSerializer` exposes `schema_version`.
   - `WorkflowExecutionSerializer` exposes `workflow_snapshot_id`, `schema_version`, and computed `version` (`workflow_snapshot.version` when pinned to a version, else `null` for draft runs). `list_executions` / `get_execution` use `select_related("workflow_snapshot")` to avoid N+1 lookups. `graph_snapshot` itself is intentionally not serialized in list/detail responses to keep 1s/2s polling payloads small; it is persisted durably on the row.
   - Trigger endpoint accepts `{ input_payload?, snapshot_id? }`.
   - Editor UI:
     - Header badges: `Inactive` (when deactivated), `Published v{n}` or `Not published`, and `Draft differs` when canvas content differs semantically from the active published snapshot.
     - Buttons: **Publish** (confirmation modal; saves dirty canvas first, then publishes `v{n+1}`), **Run draft** (saves dirty canvas first, freezes draft, `version=null` → `Draft` badge), **Run v{n} / Run published** (runs `active_snapshot_id` without touching draft edits).
     - **Runs** tab: manual run card with **Run draft**, **Run published v{n}**, and **Activate / Deactivate** toggle; run list and run detail show `v{n}` vs `Draft` badges and pinned-version captions.
     - **Snapshots (Versions)** tab: `Published` badge on `active_snapshot`, per-version **Run** button, Preview drawer with **Run v{n}**, and Restore-to-draft flow clearly separated from publishing.

## Alternatives considered

- **Separate `WorkflowVersion` table alongside `WorkflowSnapshot`:** rejected. `WorkflowSnapshot` already had immutable `graph` JSON, per-workflow unique `version`, author, and timestamp. Two parallel version stores would duplicate data and invite drift over which one is authoritative.
- **Run from the live draft at worker pickup (status quo):** rejected. Queued runs and future retries must execute a deterministic graph decided at trigger time, not whatever happens to be saved when a worker frees up.
- **Create a `WorkflowSnapshot` row on every draft test run:** rejected. Running a draft 50 times while debugging would spam `v1`–`v50` into version history and dilute published versions. Freezing `graph_snapshot` JSON directly on `WorkflowExecution` gives full immutability and reproducibility without polluting version numbers; `workflow_snapshot` is set when the user explicitly ran a version.
- **Cancel queued runs on deactivate:** deferred. Requires cooperative cancellation checks inside the engine loop and cancellation states. For Level A now, deactivation blocks new triggers while in-flight runs finish deterministically on their pinned graph.
- **Make Restore auto-publish:** rejected. Restoring is an edit-draft operation; silently changing what future published runs execute without an explicit publish action would surprise users and break invariants for concurrent editors.

## Consequences

- Every new run — sync or async, draft or version — executes the exact graph captured when it was triggered. Publishing `v2` while a `v1` run sits in Redis does not affect that `v1` run.
- Draft editing is completely decoupled from published execution and from in-flight runs.
- Brief Phase 3 retries / failed-run re-execution now have a safe foundation: a retry can re-execute `execution.graph_snapshot` (plus a retry attempt counter) rather than reading mutable draft tables.
- Existing historical executions are backfilled non-destructively: `workflow_snapshot=NULL`, `graph_snapshot={}`. For those legacy rows only, `_materialize_run_graph` falls back to loading live `WorkflowNode`/`WorkflowEdge` rows (preserving prior behavior for old data); legacy runs show `Draft` in the UI.
- `is_active` is enforced at `trigger_manual` today. When scheduled/webhook triggers are added later, they must apply the same `is_active` gate before creating executions.
