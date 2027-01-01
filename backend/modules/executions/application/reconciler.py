"""Recover executions that stayed queued too long (e.g. after Redis data loss)."""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from modules.executions import tasks as execution_tasks
from modules.executions.models import WorkflowExecution

logger = logging.getLogger(__name__)


def reconcile_stale_executions(*, ttl_seconds=None, max_attempts=None, dispatch=None):
    """Re-dispatch stale `queued` executions, or fail them after the attempt cap.

    Postgres is source of truth; Redis is transport only. Each pass increments
    enqueue_attempts atomically so a broken broker cannot cause infinite retries.
    """
    ttl = ttl_seconds if ttl_seconds is not None else getattr(settings, "FLOWFORGE_EXECUTION_QUEUE_TTL_SECONDS", 300)
    cap = max_attempts if max_attempts is not None else getattr(settings, "FLOWFORGE_EXECUTION_MAX_ENQUEUE_ATTEMPTS", 3)
    cutoff = timezone.now() - timedelta(seconds=ttl)
    candidate_ids = list(
        WorkflowExecution.objects.filter(status=WorkflowExecution.Status.QUEUED, created_at__lt=cutoff)
        .order_by("created_at")
        .values_list("pk", flat=True)
    )
    stats = {"scanned": len(candidate_ids), "requeued": 0, "failed": 0, "skipped": 0}
    sender = dispatch or execution_tasks.run_workflow_execution.delay

    for execution_id in candidate_ids:
        with transaction.atomic():
            execution = WorkflowExecution.objects.select_for_update().get(pk=execution_id)
            if execution.status != WorkflowExecution.Status.QUEUED or execution.created_at >= cutoff:
                continue
            if execution.enqueue_attempts >= cap:
                execution.status = WorkflowExecution.Status.FAILED
                execution.error = (
                    f"Execution stayed queued longer than {ttl}s and reached {cap} dispatch attempts."
                )
                execution.finished_at = timezone.now()
                execution.save(update_fields=["status", "error", "finished_at"])
                stats["failed"] += 1
                continue
            execution.enqueue_attempts += 1
            execution.save(update_fields=["enqueue_attempts"])

        try:
            sender(str(execution_id))
        except Exception:
            logger.exception("Reconciler could not re-dispatch execution %s", execution_id)
            stats["skipped"] += 1
        else:
            stats["requeued"] += 1

    return stats
