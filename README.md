# Stepweft

A multi-tenant workflow automation platform. Teams can design a workflow graph
visually, publish immutable versions from a draft, run drafts or published
versions, and inspect every node's output and timing.

## Status: first-sprint MVP

Working today:

- Session auth with CSRF-protected mutations
- Organizations (tenants), memberships, and roles: Owner / Admin / Member
- Workflow CRUD, atomic full-graph save/load, versioned snapshots and atomic restore
- Draft vs. published lifecycle: immutable numbered versions backed by
  `WorkflowSnapshot`, Publish sets `active_snapshot`, checkpoints don't publish,
  restore only updates draft (ADR-012)
- Version-pinned executions: every run stores a frozen `graph_snapshot` at trigger
  time (plus `workflow_snapshot` FK for version runs), so draft edits or newer
  publishes never change what a queued run or retry executes
- Activate/Deactivate lifecycle: inactive workflows reject new runs (HTTP 400)
  while already queued/running runs finish on their pinned graph
- Visual editor based on React Flow with `manual_trigger`, `http_request`,
  `condition`, and `email_send` nodes
- Email automation with `{{path}}` templating from the run payload or previous
  nodes; local development captures messages as files
- Backend-authoritative graph validation on save and run (supported node types,
  node/edge integrity, condition handles, cycle detection, start-node check)
- Durable executions with per-node status, input/output, and timing; synchronous
  by default or asynchronous via Celery + Redis (`STEPWEFT_ASYNC_EXECUTIONS=True`)
  with atomic `queued -> running` claiming and stale-queue reconciliation
- Run history with live polling while runs are queued/running, and snapshot
  preview/restore inside the editor

Planned next: failure recovery (per-node retries/backoff, timeouts, idempotency
keys, durable outbox, stale-`running` leases, failed-step retry), SSRF protection
for HTTP nodes, credential/connector isolation, WebSocket/Channels live updates,
and hosted deployment.

## Tech stack

- Backend: Django + Django REST Framework, PostgreSQL, Celery + Redis (optional
  async execution), session auth, RBAC
- Frontend: Vite + React + TypeScript, React Router, TanStack Query, Axios,
  React Flow
- Tests: Django test runner against an in-memory SQLite test database
- Architecture decisions: [`docs/adr/`](docs/adr/)

## Quick start (local)

Prerequisites: Python 3.12+, Node 20+, and a running PostgreSQL instance.
Redis is only needed when running executions asynchronously (or to run a Celery
worker). To start Redis locally with Docker:

```powershell
docker run -d --name stepweft-redis -p 6379:6379 redis:7-alpine
```

### 1. Backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Create `backend/.env`:

```dotenv
DATABASE_URL=postgresql://postgres:YOUR_PASSWORD@127.0.0.1:5432/Stepweft
SECRET_KEY=replace-with-a-long-random-value

# Local email capture. Switch to smtp.EmailBackend plus EMAIL_HOST etc. for real delivery.
EMAIL_BACKEND=django.core.mail.backends.filebased.EmailBackend
EMAIL_FILE_PATH=./.emails
DEFAULT_FROM_EMAIL="Stepweft <no-reply@stepweft.local>"

# Optional async execution via Celery + Redis (synchronous when false/unset).
CELERY_BROKER_URL=redis://127.0.0.1:6379/0
CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/1
STEPWEFT_ASYNC_EXECUTIONS=True
STEPWEFT_EXECUTION_QUEUE_TTL_SECONDS=300
STEPWEFT_EXECUTION_MAX_ENQUEUE_ATTEMPTS=3
STEPWEFT_RECONCILE_ON_STARTUP=True
```

Apply migrations, seed the admin, and start the API:

```powershell
python manage.py migrate
python manage.py seed_admin
python manage.py runserver
```

When `STEPWEFT_ASYNC_EXECUTIONS=True` (and not using eager test mode), also start
at least one worker in a second terminal so queued runs execute:

```powershell
celery -A config worker -l info -Q workflows --concurrency=2
```

PostgreSQL is the source of truth and Redis only transports task messages. If a
message is lost while a row stays `queued`, the worker reconciles stale rows on
startup; you can also run reconciliation on a schedule or loop:

```powershell
python manage.py reconcile_executions
python manage.py reconcile_executions --loop --interval 60
```

The seeder is idempotent. Defaults:

- Username: `admin`
- Email: `admin@stepweft.local`
- Password: `Admin123!ChangeMe`

Change the password after the first login. To rotate the seeded password later:

```powershell
python manage.py seed_admin --reset-password
```

### 2. Frontend

```powershell
cd frontend/frontend
npm install
npm run dev
```

Open <http://127.0.0.1:5173>. The Vite dev server proxies `/api` and `/admin` to
`http://127.0.0.1:8000`.

## Build your first workflow

1. Sign in and open a workspace, or create one from the overview.
2. Choose **New workflow** and give it a name.
3. On the canvas, click **Add trigger** (or the palette's **Manual trigger**).
4. Add an **HTTP request**. Its default config calls
   `https://jsonplaceholder.typicode.com/todos/1`, which returns a sample todo.
5. Drag from the trigger's bottom handle to the HTTP node's top handle.
6. Click **Save graph**, then **Run draft** (or **Publish** then **Run v1**).
7. Open the **Runs** tab to see each node's status, output, duration, and version badge.

### Your first email automation

1. Create a workflow and add a **Manual trigger**.
2. Add a **Send email** node and connect the trigger to it.
3. Select the email node. The default config sends a welcome message to
   `{{input.email}}` with `{{input.name}}` in the subject and body.
4. Keep the default run payload (`name` and `email`) or change it in the **Runs**
   tab.
5. Click **Run draft**, then open **Runs** to inspect the email node's output.

In local development the message is written to `backend/.emails/`. For real
delivery, set `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend` and
configure `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`,
`EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, and `DEFAULT_FROM_EMAIL`.

Supported placeholders in email fields: `{{input.email}}`,
`{{input.name}}`, `{{last.body.title}}`, and `{{nodes.<node-uuid>.body.title}}`.
You can also use `{"from": "input.email"}` in any config field.

### Versions, publishing, and run pinning

- **Draft** is the live canvas (`WorkflowNode` / `WorkflowEdge` tables). Saving the
  graph only edits the draft.
- **Publish** (top bar, or **Publish v{n}** in **Versions (Snapshots)**) validates
  the saved draft (saving dirty canvas edits first), creates immutable snapshot
  `v{n+1}`, and sets it as `active_snapshot`. Publishing requires at least one
  valid node and an Owner/Admin role.
- **Save checkpoint** (formerly "Create snapshot", `POST .../snapshots/`) creates
  the next numbered immutable `WorkflowSnapshot` as a version checkpoint **without**
  changing the published version. Both checkpoints and publishes share the same
  monotonic per-workflow `version` sequence.
- **Run draft** saves dirty canvas edits, freezes a copy of that draft into the
  run's `graph_snapshot`, and runs it. It does not create a snapshot version, so
  testing repeatedly never spams version history. Runs list/detail show `Draft`
  (API `version: null`).
- **Run v{n} / Run published** runs `active_snapshot_id` (or any specific version's
  **Run** button in **Versions (Snapshots)** / Preview drawer) by passing
  `snapshot_id` to `POST .../executions/`. It ignores unsaved draft edits and never
  writes to the draft. Runs show `v{n}` (API `version: n`, `workflow_snapshot_id`).
- **Pinning guarantee:** once triggered, a run executes its frozen `graph_snapshot`.
  Editing the draft, publishing a newer version, or deleting draft nodes before a
  worker picks up a queued run never changes what that run executes.
- **Restore** copies an immutable version into the draft atomically. It does not
  edit the snapshot and does not change the published version until you Publish.
- **Activate / Deactivate** (Runs tab manual run card) toggles `is_active`.
  Deactivating blocks all new runs (HTTP 400) while already queued or running runs
  still finish on their pinned graph.

Key versioning endpoints (all under `/api/v1/organizations/{org_id}/workflows/{workflow_id}/`):

| Method & path | Effect |
|---|---|
| `POST publish/` | Validate draft, create next immutable version, set `active_snapshot` → `201 {workflow, snapshot}` |
| `POST activate/` / `POST deactivate/` | Set `is_active` (`true` / `false`) → `200 Workflow` |
| `POST snapshots/` | Create next immutable checkpoint version without publishing → `201 WorkflowSnapshot` |
| `POST snapshots/{snapshot_id}/restore/` | Replace draft graph/metadata from snapshot (published version unchanged) → `200` |
| `POST executions/` | Body `{input_payload?, snapshot_id?}` — omit `snapshot_id` for draft run, pass version UUID to pin to a version → `201 WorkflowExecution` |

Editor behavior worth knowing:

- **Snapshot / Save checkpoint** is disabled while the graph has unsaved changes.
- **Restore** asks for confirmation and discards unsaved canvas changes.
- HTTP URLs must include `http://` or `https://`.

## Tests

```powershell
cd backend
$env:DJANGO_SETTINGS_MODULE = "config.settings.test"
python manage.py test modules.identity
python manage.py test modules.workflows
python manage.py test modules.executions
python manage.py test modules.organizations
```

Run each app separately: Python's unittest discovery does not support several
app labels that all expose a `tests` module. The `modules.organizations` suite
includes pre-existing Windows/Django-6 environment assertions that can fail
independently of application behavior.
