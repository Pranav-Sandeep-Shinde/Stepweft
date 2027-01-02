from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from modules.executions.application.execution_service import ExecutionService
from modules.executions.models import WorkflowExecution
from modules.executions.tasks import run_workflow_execution
from modules.organizations.models import Organization, OrganizationMembership
from modules.workflows.models import Workflow, WorkflowEdge, WorkflowNode

User = get_user_model()


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="Stepweft <no-reply@stepweft.local>",
)
class ExecutionVersionPinningTests(APITestCase):
    def setUp(self):
        mail.outbox = []
        self.owner = User.objects.create_user(username="pin-owner", password="password")
        self.org = Organization.objects.create(name="PinCo", slug="pinco", created_by=self.owner)
        OrganizationMembership.objects.create(
            organization=self.org, user=self.owner, role=OrganizationMembership.Role.OWNER
        )
        self.workflow = Workflow.objects.create(
            organization=self.org, created_by=self.owner, name="Pinned flow"
        )
        self.start_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        self.email_id = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        self.client.force_authenticate(self.owner)
        self._save_draft("v1 subject")
        self.trigger_url = reverse(
            "execution-list",
            kwargs={"organization_id": self.org.pk, "workflow_id": self.workflow.pk},
        )

    def _draft_payload(self, subject):
        return {
            "nodes": [
                {
                    "id": self.start_id,
                    "node_type": "manual_trigger",
                    "name": "Start",
                    "configuration": {},
                    "position_x": 0,
                    "position_y": 0,
                },
                {
                    "id": self.email_id,
                    "node_type": "email_send",
                    "name": "Email step",
                    "configuration": {
                        "to": "alex@example.com",
                        "subject": subject,
                        "body": "Hi Alex",
                    },
                    "position_x": 200,
                    "position_y": 0,
                },
            ],
            "edges": [
                {
                    "source_node_id": self.start_id,
                    "target_node_id": self.email_id,
                    "source_handle": "",
                    "target_handle": "",
                }
            ],
        }

    def _save_draft(self, subject):
        resp = self.client.put(
            reverse(
                "workflow-graph",
                kwargs={"organization_id": self.org.pk, "workflow_id": self.workflow.pk},
            ),
            self._draft_payload(subject),
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)

    def _publish(self):
        resp = self.client.post(
            reverse(
                "workflow-publish",
                kwargs={"organization_id": self.org.pk, "workflow_id": self.workflow.pk},
            ),
            {},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)
        return resp.data["snapshot"]

    def test_draft_run_freezes_graph_at_trigger_time(self):
        execution = ExecutionService().trigger_manual(
            self.owner,
            self.org.pk,
            self.workflow.pk,
            input_payload={},
            run_async=True,
        )
        self.assertIsNone(execution.workflow_snapshot_id)
        self.assertEqual(execution.status, WorkflowExecution.Status.QUEUED)

        # Edit the draft before the "worker" runs the queued execution.
        self._save_draft("edited draft subject")
        result = run_workflow_execution(str(execution.pk))

        self.assertEqual(result["status"], WorkflowExecution.Status.SUCCEEDED)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].subject, "v1 subject")
        execution.refresh_from_db()
        self.assertIsNone(execution.workflow_snapshot_id)

    def test_queued_run_survives_node_deletion_in_draft(self):
        execution = ExecutionService().trigger_manual(
            self.owner,
            self.org.pk,
            self.workflow.pk,
            input_payload={},
            run_async=True,
        )
        # Replace draft with a single different node (original node ids gone from live tables).
        replacement_id = "cccccccc-cccc-cccc-cccc-cccccccccccc"
        resp = self.client.put(
            reverse(
                "workflow-graph",
                kwargs={"organization_id": self.org.pk, "workflow_id": self.workflow.pk},
            ),
            {
                "nodes": [
                    {
                        "id": replacement_id,
                        "node_type": "manual_trigger",
                        "name": "Only draft trigger",
                        "configuration": {},
                    }
                ],
                "edges": [],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)

        run_workflow_execution(str(execution.pk))
        execution.refresh_from_db()
        self.assertEqual(execution.status, WorkflowExecution.Status.SUCCEEDED)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].subject, "v1 subject")
        node_execs = list(execution.node_executions.order_by("created_at"))
        self.assertEqual(len(node_execs), 2)
        # FK to live WorkflowNode is null when deleted, but snapshot ids/type/name are preserved.
        self.assertIsNone(node_execs[1].node_id)
        self.assertEqual(str(node_execs[1].node_id_snapshot), self.email_id)
        self.assertEqual(node_execs[1].node_name, "Email step")

    def test_run_published_snapshot_pins_version_and_ignores_later_publish(self):
        v1 = self._publish()
        self._save_draft("v2 subject")
        v2 = self._publish()
        self.assertEqual(v2["version"], 2)

        # Run v1 explicitly via snapshot_id, synchronously.
        resp = self.client.post(
            self.trigger_url,
            {"input_payload": {}, "snapshot_id": v1["id"]},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)
        self.assertEqual(resp.data["version"], 1)
        self.assertEqual(str(resp.data["workflow_snapshot_id"]), str(v1["id"]))
        self.assertEqual(resp.data["status"], "succeeded")
        self.assertEqual(mail.outbox[-1].subject, "v1 subject")

        # Run draft explicitly (no snapshot_id): labelled with version None and uses current draft.
        draft_resp = self.client.post(
            self.trigger_url, {"input_payload": {}}, format="json"
        )
        self.assertEqual(draft_resp.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(draft_resp.data["version"])
        self.assertIsNone(draft_resp.data["workflow_snapshot_id"])
        self.assertEqual(mail.outbox[-1].subject, "v2 subject")

        # Running a queued published version after draft edits still uses the snapshot.
        with (
            override_settings(STEPWEFT_ASYNC_EXECUTIONS=True, CELERY_TASK_ALWAYS_EAGER=False),
            patch.object(ExecutionService, "_ensure_broker_available", return_value=None),
            patch("modules.executions.tasks.run_workflow_execution.delay"),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                queued_resp = self.client.post(
                    self.trigger_url,
                    {"input_payload": {}, "snapshot_id": v2["id"]},
                    format="json",
                )
        self.assertEqual(queued_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(queued_resp.data["status"], "queued")

        self._save_draft("v3 unpublished draft")
        run_workflow_execution(queued_resp.data["id"])
        mail_for_v2 = [m.subject for m in mail.outbox][-1]
        self.assertEqual(mail_for_v2, "v2 subject")

        # List endpoint exposes version metadata for badges.
        listing = self.client.get(self.trigger_url)
        versions = [item["version"] for item in listing.data]
        self.assertIn(1, versions)
        self.assertIn(2, versions)
        self.assertIn(None, versions)

    def test_snapshot_id_must_belong_to_same_workflow(self):
        other_workflow = Workflow.objects.create(
            organization=self.org, created_by=self.owner, name="Other flow"
        )
        other_snap = WorkflowSnapshotFactory(other_workflow)
        resp = self.client.post(
            self.trigger_url,
            {"input_payload": {}, "snapshot_id": str(other_snap.pk)},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_deactivated_workflow_blocks_new_runs_but_allows_in_flight_to_finish(self):
        snap = self._publish()

        # Queue an in-flight run first.
        with (
            override_settings(STEPWEFT_ASYNC_EXECUTIONS=True, CELERY_TASK_ALWAYS_EAGER=False),
            patch.object(ExecutionService, "_ensure_broker_available", return_value=None),
            patch("modules.executions.tasks.run_workflow_execution.delay"),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                queued = self.client.post(
                    self.trigger_url,
                    {"input_payload": {}, "snapshot_id": snap["id"]},
                    format="json",
                )
        self.assertEqual(queued.status_code, status.HTTP_201_CREATED)

        off = self.client.post(
            reverse(
                "workflow-deactivate",
                kwargs={"organization_id": self.org.pk, "workflow_id": self.workflow.pk},
            )
        )
        self.assertEqual(off.status_code, status.HTTP_200_OK)

        # Both draft and published triggers are rejected with 400.
        for payload in ({"input_payload": {}}, {"input_payload": {}, "snapshot_id": snap["id"]}):
            rejected = self.client.post(self.trigger_url, payload, format="json")
            self.assertEqual(rejected.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertIn("inactive", str(rejected.data["detail"]).lower())

        # Already-queued run still completes.
        run_workflow_execution(queued.data["id"])
        queued_exec = WorkflowExecution.objects.get(pk=queued.data["id"])
        self.assertEqual(queued_exec.status, WorkflowExecution.Status.SUCCEEDED)

    def test_legacy_execution_without_graph_snapshot_falls_back_to_live_graph(self):
        execution = WorkflowExecution.objects.create(
            organization=self.org,
            workflow=self.workflow,
            triggered_by=self.owner,
            status=WorkflowExecution.Status.QUEUED,
            graph_snapshot={},
        )
        result = ExecutionService().run_execution(execution.pk)
        self.assertEqual(result.status, WorkflowExecution.Status.SUCCEEDED)
        self.assertEqual(mail.outbox[-1].subject, "v1 subject")


def WorkflowSnapshotFactory(workflow):
    node = WorkflowNode.objects.filter(workflow=workflow).first()
    nodes = (
        [
            {
                "id": str(node.pk),
                "node_type": node.node_type,
                "name": node.name,
                "configuration": node.configuration,
                "position_x": node.position_x,
                "position_y": node.position_y,
            }
        ]
        if node
        else []
    )
    from modules.workflows.models import WorkflowSnapshot

    return WorkflowSnapshot.objects.create(
        workflow=workflow,
        version=1,
        name=workflow.name,
        description=workflow.description,
        graph={"nodes": nodes, "edges": []},
    )
