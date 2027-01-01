import importlib.util
import os
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from modules.executions.application.exceptions import ExecutionQueueUnavailable
from modules.executions.application.execution_service import ExecutionService
from modules.executions.application.reconciler import reconcile_stale_executions
from modules.executions.models import WorkflowExecution
from modules.executions.tasks import run_workflow_execution
from modules.organizations.models import Organization, OrganizationMembership
from modules.workflows.models import Workflow, WorkflowEdge, WorkflowNode

User = get_user_model()


class AsyncExecutionTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="async-owner", password="password")
        self.org = Organization.objects.create(name="AsyncCo", slug="asyncco", created_by=self.owner)
        OrganizationMembership.objects.create(
            organization=self.org, user=self.owner, role=OrganizationMembership.Role.OWNER
        )
        self.workflow = Workflow.objects.create(
            organization=self.org, created_by=self.owner, name="Async flow"
        )
        start = WorkflowNode.objects.create(
            workflow=self.workflow,
            node_type="manual_trigger",
            name="Start",
            configuration={"payload": {"source": "test"}},
        )
        step = WorkflowNode.objects.create(
            workflow=self.workflow,
            node_type="condition",
            name="Check",
            configuration={"field": "input.source", "operator": "==", "value": "test"},
        )
        WorkflowEdge.objects.create(source_node=start, target_node=step)
        self.client.force_authenticate(self.owner)
        self.url = reverse(
            "execution-list",
            kwargs={"organization_id": self.org.pk, "workflow_id": self.workflow.pk},
        )

    @override_settings(STEPWEFT_ASYNC_EXECUTIONS=True, CELERY_TASK_ALWAYS_EAGER=True)
    def test_async_eager_completes_and_records_enqueue_attempt(self):
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(self.url, {"input_payload": {"source": "test"}}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(WorkflowExecution.objects.count(), 1)
        execution = WorkflowExecution.objects.get()
        self.assertEqual(execution.status, WorkflowExecution.Status.SUCCEEDED)
        self.assertEqual(execution.enqueue_attempts, 1)
        self.assertEqual(execution.node_executions.count(), 2)

    def test_broker_unavailable_returns_503_without_orphan_row(self):
        with override_settings(STEPWEFT_ASYNC_EXECUTIONS=True, CELERY_TASK_ALWAYS_EAGER=False):
            with patch.object(
                ExecutionService, "_ensure_broker_available", side_effect=ExecutionQueueUnavailable("unavailable")
            ):
                resp = self.client.post(self.url, {"input_payload": {}}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(WorkflowExecution.objects.count(), 0)

    @override_settings(STEPWEFT_ASYNC_EXECUTIONS=True, CELERY_TASK_ALWAYS_EAGER=False)
    def test_task_redelivery_is_idempotent(self):
        with patch.object(ExecutionService, "_ensure_broker_available", return_value=None):
            with patch("modules.executions.tasks.run_workflow_execution.delay") as delay_mock:
                def run_immediately(execution_id):
                    run_workflow_execution(execution_id)

                delay_mock.side_effect = run_immediately
                with self.captureOnCommitCallbacks(execute=True):
                    resp = self.client.post(self.url, {"input_payload": {"source": "test"}}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        execution = WorkflowExecution.objects.get()
        self.assertEqual(execution.status, WorkflowExecution.Status.SUCCEEDED)
        node_count = execution.node_executions.count()

        # Redelivered message must not execute nodes again.
        result = run_workflow_execution(str(execution.pk))
        execution.refresh_from_db()
        self.assertEqual(result["status"], WorkflowExecution.Status.SUCCEEDED)
        self.assertEqual(execution.node_executions.count(), node_count)


class StaleQueueReconcilerTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="rec-owner", password="password")
        self.org = Organization.objects.create(name="RecCo", slug="recco", created_by=self.owner)
        OrganizationMembership.objects.create(
            organization=self.org, user=self.owner, role=OrganizationMembership.Role.OWNER
        )
        self.workflow = Workflow.objects.create(organization=self.org, created_by=self.owner, name="Flow")

    def _create_stale_queued(self, attempts=1):
        execution = WorkflowExecution.objects.create(
            organization=self.org,
            workflow=self.workflow,
            triggered_by=self.owner,
            status=WorkflowExecution.Status.QUEUED,
            enqueue_attempts=attempts,
        )
        stale_time = timezone.now() - timedelta(seconds=600)
        WorkflowExecution.objects.filter(pk=execution.pk).update(created_at=stale_time)
        execution.refresh_from_db()
        return execution

    def test_stale_queued_is_redispatched(self):
        execution = self._create_stale_queued(attempts=1)
        dispatch = MagicMock()
        stats = reconcile_stale_executions(ttl_seconds=300, max_attempts=3, dispatch=dispatch)
        self.assertEqual(stats["requeued"], 1)
        dispatch.assert_called_once_with(str(execution.pk))
        execution.refresh_from_db()
        self.assertEqual(execution.status, WorkflowExecution.Status.QUEUED)
        self.assertEqual(execution.enqueue_attempts, 2)

    def test_stale_queued_at_cap_is_failed(self):
        execution = self._create_stale_queued(attempts=3)
        dispatch = MagicMock()
        stats = reconcile_stale_executions(ttl_seconds=300, max_attempts=3, dispatch=dispatch)
        self.assertEqual(stats["failed"], 1)
        dispatch.assert_not_called()
        execution.refresh_from_db()
        self.assertEqual(execution.status, WorkflowExecution.Status.FAILED)
        self.assertIn("queued longer than", execution.error)


class StepweftExecutionConfigTests(SimpleTestCase):
    def test_celery_app_and_task_names_use_stepweft(self):
        from config import celery_app

        self.assertEqual(celery_app.main, "stepweft")
        self.assertEqual(run_workflow_execution.name, "stepweft.run_workflow_execution")
        self.assertEqual(
            celery_app.conf.task_routes["stepweft.run_workflow_execution"]["queue"],
            "workflows",
        )

    def test_local_settings_resolve_stepweft_flags_after_env_load(self):
        # base.py is already imported (with default False); local.py must re-resolve
        # execution_settings after reading .env / environment overrides.
        local_path = Path(__file__).resolve().parents[2] / "config" / "settings" / "local.py"
        overrides = {
            "STEPWEFT_ASYNC_EXECUTIONS": "true",
            "STEPWEFT_EXECUTION_QUEUE_TTL_SECONDS": "123",
            "STEPWEFT_EXECUTION_MAX_ENQUEUE_ATTEMPTS": "7",
            "STEPWEFT_RECONCILE_ON_STARTUP": "false",
        }
        with patch.dict(os.environ, overrides, clear=False):
            spec = importlib.util.spec_from_file_location(
                "config.settings._local_stepweft_flags_test", local_path
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

        self.assertTrue(module.STEPWEFT_ASYNC_EXECUTIONS)
        self.assertEqual(module.STEPWEFT_EXECUTION_QUEUE_TTL_SECONDS, 123)
        self.assertEqual(module.STEPWEFT_EXECUTION_MAX_ENQUEUE_ATTEMPTS, 7)
        self.assertFalse(module.STEPWEFT_RECONCILE_ON_STARTUP)
