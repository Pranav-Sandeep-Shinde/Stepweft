# ADR-010

## Title

Project Rename: FlowForge → Stepweft

## Status

Accepted - implemented on `feat/workflow-domain-models` on 2026-12-27 and applied
to `develop` (Phases 1–2) on 2027-01-01.

Builds on:

- [ADR-001 through ADR-009](.) — all prior decision records remain valid; historical
  artifact IDs (`FF-001`, `FF-002A`, etc.) are retained for traceability while
  product naming across code, docs, and demo assets is unified as **Stepweft**.

## Context

The project was originally named **FlowForge**. Before publishing a public demo
and source repository for learning, recruiter visibility, and sharing with my
current manager, I checked for name conflicts in public records.

App names are governed by trademark / unfair-competition law rather than
copyright (copyright covers code and creative assets). The check found:

- Multiple active products named **FlowForge** in the *same* workflow-automation
  category, including [getflowforge.io](https://getflowforge.io/) (displays
  `FlowForge™`, "Trademark pending", direct Zapier/n8n competitor),
  [Str8in's FlowForge](https://str8in.com/flowforge) (multi-tenant workflow
  automation on AWS Marketplace), and [DeveloperSarim/FlowForge](https://github.com/DeveloperSarim/FlowForge)
  (self-hosted workflow automation).
- Additional software using the name: `flowforge.dev` / PyPI `flowforge-sdk`,
  FlowForgeSoft LLC, `flowforge.sh`, `useflowforge.app`, `flowforge.biz`,
  `flowforgelabs.in`, `flowforgeco.com`.
- [FlowFuse Inc. rebranded from FlowForge in 2023](https://flowfuse.com/blog/2023/08/flowforge-is-now-flowfuse)
  explicitly after a trademark challenge.
- USPTO exact-match application `97284357` (FLOWFORGE, class 9/42 low-code
  software) was expressly abandoned in September 2023 as part of that rebrand;
  older US registration `0734420` (metallic flooring) expired in 1987 and
  EUIPO `004619227` (class 6 metal) is also expired.

There is therefore no live US federal registration for FLOWFORGE in software,
but common-law rights arise from use, several companies are actively using the
name in the same market, and one claims a pending trademark. For a public
portfolio project, the name also hurts discoverability: searching "FlowForge"
buries this repository under unrelated products and makes the work look like a
clone rather than an original project.

## Decision

1. **Rename the product to `Stepweft`.**
   - "Step" reflects graph execution; "weft" evokes weaving individual steps into
     a durable, inspectable run trail.
   - Checked against general web search, GitHub, PyPI, npm, and Justia/USPTO
     trademark listings: no exact software product, package, repository, or
     trademark filing for `Stepweft` was found at decision time.

2. **Rename identifiers consistently across the codebase and docs.**
   - User-facing brand: `FlowForge` → `Stepweft` in the SPA, HTML metadata,
     default email templates, `DEFAULT_FROM_EMAIL`, docs, ADRs, and demo assets.
   - Configuration prefix: `FLOWFORGE_*` → `STEPWEFT_*` in settings, `.env`,
     README, reconciler, and ADRs (`STEPWEFT_ASYNC_EXECUTIONS`,
     `STEPWEFT_EXECUTION_QUEUE_TTL_SECONDS`,
     `STEPWEFT_EXECUTION_MAX_ENQUEUE_ATTEMPTS`, `STEPWEFT_RECONCILE_ON_STARTUP`).
   - Celery app and task name: `flowforge` → `stepweft`,
     `stepweft.run_workflow_execution` in `config/celery.py` and
     `modules/executions/tasks.py`.
   - Package name `flowforge-backend` → `stepweft-backend` in `pyproject.toml`
     and `uv.lock`; local Redis container `stepweft-redis`; default Postgres DB
     `Stepweft`; admin seed email `admin@stepweft.local`; test-only secret/hosts
     `stepweft-test-only-secret-do-not-use-outside-tests` and
     `stepweft.example.test`.

3. **Do not rename database table names, historical `FF-xxx` IDs, or historical
   ADR numbering.**
   - Django table names such as `workflows_organization` stay unchanged so no
     schema/data migration is triggered by a branding change.
   - `FF-001`, `FF-002A`, etc. are historical traceability identifiers, not a
     brand claim.
   - References to `FlowForge` that remain in this ADR intentionally document the
     old name and trademark rationale.

4. **Repository rename on GitHub and local folder rename are follow-ups** by the
   repository owner; the code and demos do not depend on either path.

## Alternatives considered

- **Keep `FlowForge` with an "unaffiliated learning project" disclaimer:** low
  enforcement risk for a non-commercial portfolio project, but does not resolve
  search collisions or the perception of reusing an existing product's name.
- **Choose another forge/flow/loom combination:** `RelayForge`, `PipeForge`,
  `StepForge`, `FlowWeave`, `Runloom`, `LoopForge`, `FlowWright`, `PranaFlow`,
  `Weftline`, `WorkRail`, `RelayDeck`, and `Taskrail` were all occupied by
  software products or agents by late 2026.
- **Name after the author (`PranaFlow` / `Pranaweft`):** `PranaFlow` is crowded
  with wellness and AI products; a coined product name reads more professionally
  while still being uniquely associated with its builder.

## Consequences

- The project has a distinctive, searchable name with no known exact collision
  in software or trademark registries at the time of writing.
- Renaming touched backend settings/code/tests, frontend UI strings and metadata,
  docs/ADRs, and package metadata. No database schema or data migration is
  required because the brand is not stored in application tables.
- `STEPWEFT_*` environment variables and the `stepweft.run_workflow_execution`
  task name are breaking changes for any running deployment or stale Redis
  messages using `FLOWFORGE_*` / `flowforge.*`; restart API and worker processes
  (and purge stale broker messages if any were queued under the old task name).
- Existing Celery task-name references in `backend/.pytest_cache` are disposable
  local cache artifacts and are not part of the source tree.
- This is a practical clearance check, not a formal legal opinion. If the
  project is ever commercialized, obtain a full trademark clearance search in
  the target jurisdictions before investing in branding.
