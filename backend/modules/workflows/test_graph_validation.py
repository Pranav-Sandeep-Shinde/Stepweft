from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from modules.organizations.models import Organization, OrganizationMembership
from modules.workflows.models import Workflow, WorkflowEdge, WorkflowNode

User = get_user_model()


class WorkflowGraphValidationApiTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="gowner", password="password")
        self.org = Organization.objects.create(name="GraphCo", slug="graphco", created_by=self.owner)
        OrganizationMembership.objects.create(
            organization=self.org, user=self.owner, role=OrganizationMembership.Role.OWNER
        )
        self.workflow = Workflow.objects.create(organization=self.org, created_by=self.owner, name="Flow")
        self.client.force_authenticate(self.owner)
        self.url = reverse("workflow-graph", kwargs={"organization_id": self.org.pk, "workflow_id": self.workflow.pk})

    def test_rejects_unsupported_node_type(self):
        resp = self.client.put(self.url, {
            "nodes": [{"id": "11111111-1111-1111-1111-111111111111", "node_type": "unknown", "name": "Bad", "configuration": {}}],
            "edges": [],
        }, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("unsupported type", str(resp.data).lower())

    def test_rejects_cycle(self):
        resp = self.client.put(self.url, {
            "nodes": [
                {"id": "11111111-1111-1111-1111-111111111111", "node_type": "manual_trigger", "name": "A", "configuration": {}},
                {"id": "22222222-2222-2222-2222-222222222222", "node_type": "http_request", "name": "B", "configuration": {"url": "https://example.com"}},
            ],
            "edges": [
                {"source_node_id": "11111111-1111-1111-1111-111111111111", "target_node_id": "22222222-2222-2222-2222-222222222222"},
                {"source_node_id": "22222222-2222-2222-2222-222222222222", "target_node_id": "11111111-1111-1111-1111-111111111111"},
            ],
        }, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("cycle", str(resp.data).lower())

    def test_rejects_invalid_condition_handle(self):
        resp = self.client.put(self.url, {
            "nodes": [
                {"id": "11111111-1111-1111-1111-111111111111", "node_type": "manual_trigger", "name": "Start", "configuration": {}},
                {"id": "22222222-2222-2222-2222-222222222222", "node_type": "condition", "name": "Check", "configuration": {"field": "input.x", "operator": "==", "value": 1}},
                {"id": "33333333-3333-3333-3333-333333333333", "node_type": "http_request", "name": "HTTP", "configuration": {"url": "https://example.com"}},
            ],
            "edges": [
                {"source_node_id": "11111111-1111-1111-1111-111111111111", "target_node_id": "22222222-2222-2222-2222-222222222222"},
                {"source_node_id": "22222222-2222-2222-2222-222222222222", "target_node_id": "33333333-3333-3333-3333-333333333333", "source_handle": "maybe"},
            ],
        }, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("handle", str(resp.data).lower())
