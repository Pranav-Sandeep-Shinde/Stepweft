# ADR-008

## Title

Asynchronous Workflow Execution with Celery and Redis

## Status

Accepted - implemented on `develop` (Phase 2); recorded on 2027-01-01.

Supersedes the synchronous-only execution path described in:

- [ADR-005 - MVP Execution Engine and SPA Frontend Integration](ADR-005-mvp-execution-engine-and-spa.md)

Builds on:

- [ADR-007 - Email Automation Node with Template Rendering and Configurable Delivery](ADR-007-email-automation-node.md)
- [ADR-011 - Workflow Graph Validation](ADR-011-workflow-graph-validation.md)

## Context

In the MVP and email feature, `ExecutionService.trigger_manual` executed the whole
graph inside the HTTP request. That design had four problems for real end-user
automation:

1. A slow HTTP node or SMTP server held the web request (and a WSGI worker) open
   until every node finished, producing timeouts and poor editor responsiveness.
2. A process crash during a run lost the in-flight execution.
3. There was no back-pressure or isolation between API traffic and execution
   traffic: a burst of runs could starve the web app.
4. The product goal is service isolation where one failing component does not take
   the others down. This requires a durable handoff between the API and workers.

The agreed increment is a modular monolith plus dedicated Celery worker processes
and Redis as the broker, with PostgreSQL as the durable source of truth. A full
microservice split (including a standalone email service) is deliberately deferred.

## Decision

1. **Use Celery with Redis as the broker and result backend.**
   - `celery` and `redis` are declared in `backend/pyproject.toml` and
     `backend/requirements.txt` (the latter is what README setup installs).
   - `backend/config/celery.py` defines the Celery app `stepweft`, autodiscovers
     tasks, and declares direct-exchange queues: `workflows` for graph executions
     and `email` reserved for a future isolated mail worker. Task route
     `stepweft.run_workflow_execution` -> queue `workflows`.
   - `config/__init__.py` exposes `celery_app` so Django startup loads it.
   - Shared `celery_settings()` in `config.settings.base` configures broker/result
     URLs (`CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`, defaulting to
     `redis://127.0.0.1:6379/0` and `/1`), JSON-only serialization,
     `CELERY_TASK_TRACK_STARTED`, and `CELERY_TASK_TIME_LIMIT` (default `300`s).
     `local.py` and `production.py` re-resolve both `celery_settings(env)` and
     `execution_settings(env)` after `environ.Env.read_env(ENV_FILE)` so `.env`
     values are never silently ignored.

2. **Persist first, enqueue after commit; fail fast if the broker is down.**
   - `trigger_manual(..., run_async=None)` resolves `should_run_async` from
     `run_async` or `STEPWEFT_ASYNC_EXECUTIONS` (default `False`, preserving the
     synchronous path unless explicitly enabled).
   - Before creating a row in async mode (when not `CELERY_TASK_ALWAYS_EAGER`), a
     broker pre-flight check (`_ensure_broker_available`, 1s connect timeout) runs.
     An unreachable Redis raises `ExecutionQueueUnavailable` -> HTTP 503 and
     creates **no orphan execution row**.
   - The execution row is created with `status=QUEUED` inside
     `@transaction.atomic` and dispatch is registered with `transaction.on_commit`
     to call `stepweft.run_workflow_execution.delay(execution_id)`.
   - PostgreSQL remains authoritative for execution status, input payload, node
     results, and errors; Redis only carries the work message and task result.
   - If dispatch still fails inside the post-commit callback, `_enqueue_execution`
     locks the row and marks a still-`queued` execution `FAILED` with an explicit
     error and `finished_at` (the HTTP response has already committed).

3. **Make the worker task idempotent and crash-safe.**
   - `run_workflow_execution(execution_id)` in
     `backend/modules/executions/tasks.py` delegates to
     `ExecutionService.run_execution`, returning `{"status": "missing"}` if the
     execution ID does not exist.
   - `_run` atomically claims the row with
     `UPDATE ... WHERE id = ... AND status = 'queued'` -> `status = 'running'`
     before executing any node. A duplicate/redelivered task sees a non-queued row
     and returns without duplicating `NodeExecution` records.
   - The persisted graph is re-validated before execution (`validate_graph`,
     ADR-011). Graphs are read from the current persisted workflow graph in this
     phase; pinning executions to immutable published versions is Phase 3.

4. **Keep the UI responsive to asynchronous state.**
   - The editor polls the selected execution every 1s while it is `queued` or
     `running`, and polls the runs list every 2s while any listed run is active,
     stopping automatically once runs reach a terminal state.
   - Triggering an async run shows a "Run queued" toast; `StatusBadge`
     distinguishes `queued`, `running`, `succeeded`, and `failed`.

5. **Operate separate web and worker processes when async is enabled.**
   - API: `python manage.py runserver` handles HTTP (and runs synchronously when
     `STEPWEFT_ASYNC_EXECUTIONS=False`).
   - Worker: `celery -A config worker -l info -Q workflows --concurrency=2`.
   - Email queue: `-Q email` is reserved for a future dedicated email worker.

## Alternatives considered

- **Keep synchronous execution only:** rejected for production automation; a slow
  SMTP server or HTTP endpoint blocks the web worker. Kept as the default opt-out
  during transition for local compatibility.
- **Run async jobs in Django daemon threads:** rejected; no durability, no
  back-pressure, and in-flight runs die with the web process.
- **Database-backed queue without Redis:** considered, but Celery + Redis provides
  mature queue routing and worker isolation; Postgres stays the source of truth.
- **Split into microservices immediately:** rejected; the modular monolith keeps
  transactional graph/snapshot/execution writes simple.

## Consequences

- With `STEPWEFT_ASYNC_EXECUTIONS=True`, "Run now" returns quickly with `queued`
  and the Runs tab updates via polling without manual refresh.
- Any running API/worker processes must be restarted after changing Celery task
  names or `STEPWEFT_*` settings (task rename `flowforge.*` -> `stepweft.*` breaks
  old in-flight messages that still reference the old task name).
- Broker pre-flight prevents orphan rows when Redis is completely down, but a
  message can still be lost after publish (for example Redis restart without AOF);
  that residual gap is handled by ADR-009 reconciliation.
- Node-level side effects (HTTP calls, emails) are not yet wrapped in per-node
  idempotency keys or automatic per-node retries. Atomic claiming prevents a
  second runner from re-running a row once `running`, but crash-mid-run recovery of
  `running` executions is still a future increment.
