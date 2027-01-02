from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from modules.organizations.models import Organization, OrganizationMembership
from modules.workflows.models import Workflow, WorkflowEdge, WorkflowNode, WorkflowSnapshot

User = get_user_model()
Role = OrganizationMembership.Role


class WorkflowVersioningApiTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="ver-owner", password="password")
        self.member = User.objects.create_user(username="ver-member", password="password")
        self.outsider = User.objects.create_user(username="ver-outsider", password="password")
        self.org = Organization.objects.create(name="VerCo", slug="verco", created_by=self.owner)
        OrganizationMembership.objects.create(organization=self.org, user=self.owner, role=Role.OWNER)
        OrganizationMembership.objects.create(organization=self.org, user=self.member, role=Role.MEMBER)
        self.workflow = Workflow.objects.create(
            organization=self.org, created_by=self.owner, name="Versioned flow", description="v"
        )
        self.start_id = "11111111-1111-1111-1111-111111111111"
        self.email_id = "22222222-2222-2222-2222-222222222222"
        self._save_draft(subject="Subject v1")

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
                    "name": "Send email",
                    "configuration": {
                        "to": "alex@example.com",
                        "subject": subject,
                        "body": "Hello",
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
        self.client.force_authenticate(self.owner)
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
        self.client.force_authenticate(self.owner)
        return self.client.post(
            reverse(
                "workflow-publish",
                kwargs={"organization_id": self.org.pk, "workflow_id": self.workflow.pk},
            ),
            {},
            format="json",
        )

    def test_publish_creates_numbered_immutable_versions_and_sets_active(self):
        v1 = self._publish()
        self.assertEqual(v1.status_code, status.HTTP_201_CREATED, v1.data)
        self.assertEqual(v1.data["snapshot"]["version"], 1)
        self.assertEqual(v1.data["snapshot"]["schema_version"], 1)
        self.assertEqual(
            str(v1.data["workflow"]["active_snapshot_id"]), str(v1.data["snapshot"]["id"])
        )
        self.assertTrue(v1.data["workflow"]["is_active"])

        # Editing the draft afterwards must not mutate published v1.
        self._save_draft("Subject v2 draft")
        snap1 = WorkflowSnapshot.objects.get(pk=v1.data["snapshot"]["id"])
        self.assertEqual(self._email_subject(snap1.graph), "Subject v1")

        v2 = self._publish()
        self.assertEqual(v2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(v2.data["snapshot"]["version"], 2)
        self.assertEqual(
            str(v2.data["workflow"]["active_snapshot_id"]), str(v2.data["snapshot"]["id"])
        )

        snap1.refresh_from_db()
        self.assertEqual(self._email_subject(snap1.graph), "Subject v1")
        self.assertEqual(
            self._email_subject(WorkflowSnapshot.objects.get(pk=v2.data["snapshot"]["id"]).graph),
            "Subject v2 draft",
        )

    @staticmethod
    def _email_subject(graph):
        email_node = next(n for n in graph["nodes"] if n["node_type"] == "email_send")
        return email_node["configuration"]["subject"]

    def test_manual_snapshot_is_checkpoint_and_publish_advances_sequence(self):
        self.client.force_authenticate(self.owner)
        snap_url = reverse(
            "workflow-snapshot-list",
            kwargs={"organization_id": self.org.pk, "workflow_id": self.workflow.pk},
        )
        checkpoint = self.client.post(snap_url, {}, format="json")
        self.assertEqual(checkpoint.status_code, status.HTTP_201_CREATED)
        self.assertEqual(checkpoint.data["version"], 1)

        # A manual snapshot is a checkpoint only: it does not change the published version.
        self.workflow.refresh_from_db()
        self.assertIsNone(self.workflow.active_snapshot_id)

        published = self._publish()
        self.assertEqual(published.data["snapshot"]["version"], 2)
        self.assertEqual(
            str(published.data["workflow"]["active_snapshot_id"]),
            str(published.data["snapshot"]["id"]),
        )

    def test_publish_empty_draft_is_rejected_without_creating_version(self):
        self.client.force_authenticate(self.owner)
        self.client.put(
            reverse(
                "workflow-graph",
                kwargs={"organization_id": self.org.pk, "workflow_id": self.workflow.pk},
            ),
            {"nodes": [], "edges": []},
            format="json",
        )
        resp = self._publish()
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(WorkflowSnapshot.objects.count(), 0)
        self.workflow.refresh_from_db()
        self.assertIsNone(self.workflow.active_snapshot_id)

    def test_restore_updates_draft_without_changing_published_version(self):
        v1 = self._publish().data["snapshot"]
        self._save_draft("Subject v2")
        v2 = self._publish().data["snapshot"]

        self.client.force_authenticate(self.owner)
        restored = self.client.post(
            reverse(
                "workflow-snapshot-restore",
                kwargs={
                    "organization_id": self.org.pk,
                    "workflow_id": self.workflow.pk,
                    "snapshot_id": v1["id"],
                },
            )
        )
        self.assertEqual(restored.status_code, status.HTTP_200_OK)
        self.workflow.refresh_from_db()
        self.assertEqual(str(self.workflow.active_snapshot_id), str(v2["id"]))
        # Draft now matches v1; published v2 is untouched.
        draft_subject = WorkflowNode.objects.get(workflow=self.workflow, name="Send email").configuration[
            "subject"
        ]
        self.assertEqual(draft_subject, "Subject v1")
        v2_obj = WorkflowSnapshot.objects.get(pk=v2["id"])
        self.assertEqual(self._email_subject(v2_obj.graph), "Subject v2")
        # Node/edge counts restored cleanly.
        self.assertEqual(WorkflowNode.objects.filter(workflow=self.workflow).count(), 2)
        self.assertEqual(WorkflowEdge.objects.filter(source_node__workflow=self.workflow).count(), 1)

    def test_activate_deactivate_and_role_enforcement(self):
        base_kwargs = {"organization_id": self.org.pk, "workflow_id": self.workflow.pk}
        self.client.force_authenticate(self.owner)
        off = self.client.post(reverse("workflow-deactivate", kwargs=base_kwargs))
        self.assertEqual(off.status_code, status.HTTP_200_OK)
        self.assertFalse(off.data["is_active"])
        self.workflow.refresh_from_db()
        self.assertFalse(self.workflow.is_active)

        on = self.client.post(reverse("workflow-activate", kwargs=base_kwargs))
        self.assertEqual(on.status_code, status.HTTP_200_OK)
        self.assertTrue(on.data["is_active"])

        self.client.force_authenticate(self.member)
        for url_name in ("workflow-publish", "workflow-activate", "workflow-deactivate"):
            denied = self.client.post(reverse(url_name, kwargs=base_kwargs))
            self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(self.outsider)
        denied_outsider = self.client.post(reverse("workflow-publish", kwargs=base_kwargs))
        self.assertEqual(denied_outsider.status_code, status.HTTP_403_FORBIDDEN)
