# Stepweft

A multi-tenant workflow automation platform. Teams can design a workflow graph
visually, version it with snapshots, run it, and inspect every node's output and
timing.

## Status: first-sprint MVP

Working today:

- Session auth with CSRF-protected mutations
- Organizations (tenants), memberships, and roles: Owner / Admin / Member
- Workflow CRUD, atomic full-graph save/load, versioned snapshots and atomic restore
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

Planned next: version-pinned executions (immutable published snapshots), per-node
retries and idempotency keys, credential/connector isolation, WebSocket/Channels
live updates, and hosted deployment.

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
6. Click **Save graph**, then **Run now**.
7. Open the **Runs** tab to see each node's status, output, and duration.

### Your first email automation

1. Create a workflow and add a **Manual trigger**.
2. Add a **Send email** node and connect the trigger to it.
3. Select the email node. The default config sends a welcome message to
   `{{input.email}}` with `{{input.name}}` in the subject and body.
4. Keep the default run payload (`name` and `email`) or change it in the **Runs**
   tab.
5. Click **Run now**, then open **Runs** to inspect the email node's output.

In local development the message is written to `backend/.emails/`. For real
delivery, set `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend` and
configure `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`,
`EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, and `DEFAULT_FROM_EMAIL`.

Supported placeholders in email fields: `{{input.email}}`,
`{{input.name}}`, `{{last.body.title}}`, and `{{nodes.<node-uuid>.body.title}}`.
You can also use `{"from": "input.email"}` in any config field.

To version the graph, save it first, then open **Snapshots** and choose
**Create snapshot**. You can preview a snapshot and restore it atomically.

Editor behavior worth knowing:

- **Run now** saves unsaved graph edits before starting, because execution uses
  the persisted graph.
- **Snapshot** is disabled while the graph has unsaved changes.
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
