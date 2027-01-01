"""Celery tasks for durable workflow execution."""

from celery import shared_task

from .application.exceptions import ExecutionNotFound


@shared_task(name="flowforge.run_workflow_execution")
def run_workflow_execution(execution_id):
    """Execute a persisted WorkflowExecution in a Celery worker.

    Idempotent: ExecutionService atomically claims queued rows, so redelivery
    cannot duplicate node executions.
    """
    from .application.execution_service import ExecutionService

    try:
        execution = ExecutionService().run_execution(execution_id)
    except ExecutionNotFound:
        return {"execution_id": str(execution_id), "status": "missing"}

    return {
        "execution_id": str(execution_id),
        "status": execution.status if execution else "missing",
    }
