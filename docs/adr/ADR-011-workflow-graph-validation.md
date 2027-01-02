# ADR-011

## Title

Backend-Authoritative Workflow Graph Validation

## Status

Accepted - implemented on `develop` (Phase 1); recorded on 2027-01-01.

Updated by [ADR-012 - Version Pinning and Draft/Publish Lifecycle on WorkflowSnapshot](ADR-012-version-pinning-and-publish-lifecycle.md):
`trigger_manual` and `_run` now validate and execute the run's pinned `graph_snapshot` (immutable per run) rather than the live draft at worker pickup, except legacy rows with an empty `graph_snapshot`.

Builds on:

- [ADR-003 - Workflow CRUD and Atomic Graph API](ADR-003-workflow-crud-graph-api.md)
- [ADR-005 - MVP Execution Engine and SPA Frontend Integration](ADR-005-mvp-execution-engine-and-spa.md)

## Context

Before Phase 1, graph saves and manual execution accepted arbitrary client
payloads. The visual editor (React Flow) constrained what users normally draw,
but API callers could persist:

- unknown `node_type` values that fail mid-run after earlier side effects ran;
- edges pointing to node IDs from another workflow or nonexistent nodes;
- self-loops or cycles that rely on `max_steps` exhaustion to stop;
- condition edges with arbitrary handles the runner cannot route deterministically;
- duplicate or missing node IDs, blank names, or non-object configuration.

Validating only in the React UI is insufficient because the API is public to any
authenticated tenant member and automation must be dependable regardless of
client.

## Decision

1. **Single shared validator module.**
   - `backend/modules/workflows/application/workflow_graph.py` exposes
     `validate_graph(nodes, edges)` and `GraphValidationError(ValueError)`, plus
     `SUPPORTED_NODE_TYPES = {manual_trigger, http_request, condition, email_send}`
     and `CONDITION_HANDLES = {true, false}`.
   - Returns normalized `GraphNode` / `GraphEdge` dataclasses or raises
     `GraphValidationError` with a specific, user-readable message.

2. **Validate both on graph save and on execution preflight.**
   - Workflow service `_replace_graph` validates before replacing nodes/edges
     inside the existing transaction-atomic graph save, so invalid payloads never
     partially overwrite a working graph. Missing node IDs in save payloads are
     assigned UUIDs before validation/persistence.
   - `ExecutionService.trigger_manual` validates the persisted graph before
     creating a `WorkflowExecution` row (rejecting invalid graphs with HTTP 400 /
     `InvalidExecutionRequest` and zero runs created).
   - `ExecutionService._run` re-validates after the atomic `queued -> running`
     claim as defense-in-depth for queued/async runs whose graph may have changed
     between trigger and worker pickup; preflight failure marks the run `FAILED`
     cleanly without executing nodes.

3. **Validate the execution model we actually run today (DAG + condition branches).**
   - Reject duplicate/missing node IDs, unsupported `node_type`, blank names, and
     non-dict `configuration`.
   - Reject edges referencing unknown node IDs in the payload and self-edges.
   - Reject outgoing condition handles other than `true`/`false` when handles are
     supplied (legacy handle-less condition graphs remain allowed for compatibility).
   - Detect cycles with Kahn's topological algorithm and reject any cyclic graph.
   - Require either a `manual_trigger` node or at least one root node (indegree 0).

## Alternatives considered

- **Frontend-only validation:** rejected; trivially bypassed via direct API calls.
- **Allow cycles with a max-step budget:** rejected for now. The execution engine
  is a queue-based DAG walker with branch filtering, not a state-machine loop
  runtime; cycles produce surprising repeated side effects (duplicate emails/HTTP
  calls). Explicit loop constructs can be designed later with per-iteration
  budgets and idempotency keys.
- **JSON Schema only:** rejected as sufficient-by-itself; JSON Schema checks field
  shapes well but cross-node graph invariants (cycles, reachability, handle names,
  edge endpoint membership) are clearer and more testable in Python.

## Consequences

- Invalid graphs are rejected before persistence (on save) or before any node
  side effect runs (on manual trigger).
- Existing workflows already stored in the database are not migrated or rewritten;
  if a legacy graph violates the rules, triggering it fails fast with a clear
  validation error and prompts the user to fix and re-save it.
- Parallel fan-in joins and loop nodes are intentionally out of scope for the
  current validator/engine contract.
