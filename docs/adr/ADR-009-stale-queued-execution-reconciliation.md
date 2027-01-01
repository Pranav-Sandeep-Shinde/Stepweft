# ADR-009

## Title

Stale Queued Execution Reconciliation

## Status

Accepted - implemented on `develop` (Phase 2); recorded on 2027-01-01.

Builds on:

- [ADR-008 - Asynchronous Workflow Execution with Celery and Redis](ADR-008-celery-redis-async-executions.md)

## Context

ADR-008 made PostgreSQL the durable source of truth for executions and Redis the
Celery transport. That split is reliable for normal operation, but it leaves one
failure mode: if a queued message is lost (for example, Redis restarts without
persistence after the API committed the execution row), PostgreSQL still holds
`status = 'queued'` and no worker will ever receive the task. The UI would show a
permanently stuck run.

Celery's acknowledgements only cover messages that a worker already received.
There is no built-in reconciliation between the broker and the durable execution
table.

## Decision

1. **Bound how long a `queued` execution may wait.**
   - `STEPWEFT_EXECUTION_QUEUE_TTL_SECONDS` (default `300`) defines the stale
     threshold measured from `created_at`.
   - `STEPWEFT_EXECUTION_MAX_ENQUEUE_ATTEMPTS` (default `3`) caps total dispatch
     attempts (initial attempt + reconciler re-dispatches).

2. **Track dispatch attempts durably.**
   - Migration `executions.0002_workflowexecution_enqueue_attempts` adds
     `enqueue_attempts` (`PositiveSmallIntegerField`, schema default `0`).
   - `trigger_manual` sets `enqueue_attempts = 1` for async runs (the initial
     dispatch is attempt 1) and `0` for synchronous runs.

3. **Reconcile on worker startup and on demand / in a loop.**
   - `reconcile_stale_executions()` in
     `backend/modules/executions/application/reconciler.py` selects `queued` rows
     older than the TTL, then per row in its own transaction:
     - locks with `select_for_update()` and re-checks `status == 'queued'` and
       `created_at < cutoff` (skips rows another worker/reconciler already moved);
     - marks the row `FAILED` with an explanatory error and `finished_at` once
       `enqueue_attempts >= max_attempts`, or
     - increments `enqueue_attempts` and commits, **releasing the row lock before
       publishing** `stepweft.run_workflow_execution` to Celery.
   - Dispatch failures during a pass are logged and counted as `skipped`; because
     the attempt counter already committed, a persistently broken broker cannot
     cause infinite retries.
   - `config/celery.py` connects this to the `worker_ready` signal
     (`STEPWEFT_RECONCILE_ON_STARTUP`, default `True`, disabled in tests) guarded
     by exception logging so reconciliation never prevents a worker from booting.
   - `python manage.py reconcile_executions` runs one pass; `--ttl-seconds`,
     `--max-attempts`, `--loop`, and `--interval` allow cron/systemd or continuous
     operation without requiring Celery Beat.

4. **Keep recovery idempotent.**
   - Because `ExecutionService._run` atomically claims `queued -> running`, a
     reconciler re-dispatch racing with an original in-flight message cannot
     execute the graph twice; the losing task observes a non-queued row and exits.

## Alternatives considered

- **Rely solely on Redis persistence / AOF:** rejected as insufficient; broker
  loss is still possible, and Postgres should be able to heal its own state.
- **Celery Beat periodic task:** deferred to avoid another required process. The
  management command works with cron, systemd timers, or `--loop`, and startup
  reconciliation covers worker restarts.
- **Reconcile inside API requests:** rejected because it adds unpredictable
  latency to unrelated HTTP calls and only runs under user traffic.
- **Delete or recreate stuck rows:** rejected because it destroys audit history
  and hides the failure from the user.

## Consequences

- A run can no longer sit in `queued` forever without bound: after at most
  `max_attempts` dispatches and `ttl_seconds` of waiting, it becomes `failed` with
  a clear error in the Runs tab.
- Reconciliation covers `queued` rows only. Rows stuck in `running` after a worker
  crash mid-execution are not yet reclaimed; that requires run leases/heartbeats
  and is a planned follow-up.
- Redis AOF persistence remains recommended in production; reconciliation is a
  safety net, not a replacement for a durable broker.
