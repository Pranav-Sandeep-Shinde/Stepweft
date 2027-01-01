"""Celery application for FlowForge background execution."""

import logging
import os

from celery import Celery
from celery.signals import worker_ready
from django.conf import settings
from kombu import Exchange, Queue

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.local")

app = Celery("flowforge")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

workflows_exchange = Exchange("workflows", type="direct")
email_exchange = Exchange("email", type="direct")
app.conf.task_queues = (
    Queue("workflows", exchange=workflows_exchange, routing_key="workflows"),
    Queue("email", exchange=email_exchange, routing_key="email"),
)
app.conf.task_routes = {
    "flowforge.run_workflow_execution": {"queue": "workflows"},
}

logger = logging.getLogger(__name__)


@worker_ready.connect
def reconcile_on_worker_startup(sender=None, **kwargs):
    if not getattr(settings, "FLOWFORGE_RECONCILE_ON_STARTUP", True):
        return
    try:
        from modules.executions.application.reconciler import reconcile_stale_executions

        stats = reconcile_stale_executions()
        if any(stats.values()):
            logger.info("Startup execution reconciliation: %s", stats)
    except Exception:
        logger.exception("Startup execution reconciliation failed")
