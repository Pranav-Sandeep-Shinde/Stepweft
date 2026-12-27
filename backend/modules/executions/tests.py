from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from modules.organizations.models import Organization, OrganizationMembership
from modules.workflows.models import Workflow, WorkflowEdge, WorkflowNode

User = get_user_model()


class ExecutionApiTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="password")
        self.member = User.objects.create_user(username="member", password="password")
        self.org = Organization.objects.create(name="Acme", slug="acme", created_by=self.owner)
        OrganizationMembership.objects.create(
            organization=self.org, user=self.owner, role=OrganizationMembership.Role.OWNER
        )
        OrganizationMembership.objects.create(
            organization=self.org, user=self.member, role=OrganizationMembership.Role.MEMBER
        )
        self.workflow = Workflow.objects.create(
            organization=self.org, created_by=self.owner, name="Flow"
        )
        start = WorkflowNode.objects.create(
            workflow=self.workflow,
            node_type="manual_trigger",
            name="Start",
            configuration={"payload": {"hello": "world"}},
        )
        cond = WorkflowNode.objects.create(
            workflow=self.workflow,
            node_type="condition",
            name="Check",
            configuration={"field": "input.hello", "operator": "==", "value": "world"},
        )
        WorkflowEdge.objects.create(source_node=start, target_node=cond)

    def test_manual_trigger_creates_execution(self):
        self.client.force_authenticate(self.owner)
        url = reverse(
            "execution-list",
            kwargs={"organization_id": self.org.pk, "workflow_id": self.workflow.pk},
        )
        resp = self.client.post(url, {"input_payload": {"hello": "world"}}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data["status"], "succeeded")
        self.assertEqual(len(resp.data["node_executions"]), 2)

    def test_member_cannot_trigger(self):
        self.client.force_authenticate(self.member)
        url = reverse(
            "execution-list",
            kwargs={"organization_id": self.org.pk, "workflow_id": self.workflow.pk},
        )
        resp = self.client.post(url, {"input_payload": {}}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_list_and_detail(self):
        self.client.force_authenticate(self.owner)
        list_url = reverse(
            "execution-list",
            kwargs={"organization_id": self.org.pk, "workflow_id": self.workflow.pk},
        )
        create = self.client.post(list_url, {"input_payload": {}}, format="json")
        self.assertEqual(create.status_code, status.HTTP_201_CREATED)
        listing = self.client.get(list_url)
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertEqual(len(listing.data), 1)
        detail = self.client.get(
            reverse(
                "execution-detail",
                kwargs={
                    "organization_id": self.org.pk,
                    "workflow_id": self.workflow.pk,
                    "execution_id": create.data["id"],
                },
            )
        )
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertEqual(detail.data["id"], create.data["id"])


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="FlowForge <no-reply@flowforge.local>",
)
class EmailNodeExecutionTests(APITestCase):
    def setUp(self):
        mail.outbox = []
        self.owner = User.objects.create_user(username="email-owner", password="password")
        self.org = Organization.objects.create(
            name="Email Co", slug="email-co", created_by=self.owner
        )
        OrganizationMembership.objects.create(
            organization=self.org, user=self.owner, role=OrganizationMembership.Role.OWNER
        )
        self.workflow = Workflow.objects.create(
            organization=self.org, created_by=self.owner, name="Welcome email"
        )
        self.start = WorkflowNode.objects.create(
            workflow=self.workflow,
            node_type="manual_trigger",
            name="Start",
            configuration={},
        )
        self.email_node = WorkflowNode.objects.create(
            workflow=self.workflow,
            node_type="email_send",
            name="Welcome email",
            configuration={
                "to": "{{input.email}}",
                "subject": "Welcome, {{input.name}}",
                "body": "Hi {{input.name}},\n\nWelcome aboard!",
            },
        )
        WorkflowEdge.objects.create(source_node=self.start, target_node=self.email_node)
        self.client.force_authenticate(self.owner)

    def _run(self, payload):
        url = reverse(
            "execution-list",
            kwargs={"organization_id": self.org.pk, "workflow_id": self.workflow.pk},
        )
        return self.client.post(url, {"input_payload": payload}, format="json")

    def test_email_node_renders_payload_and_sends_message(self):
        response = self._run({"name": "Alex", "email": "alex@example.com"})

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["status"], "succeeded")
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["alex@example.com"])
        self.assertEqual(message.subject, "Welcome, Alex")
        self.assertIn("Hi Alex,", message.body)
        self.assertIn("Welcome aboard!", message.body)
        self.assertEqual(message.from_email, "FlowForge <no-reply@flowforge.local>")
        output = response.data["output"]["Welcome email"]
        self.assertTrue(output["ok"])
        self.assertEqual(output["to"], ["alex@example.com"])
        self.assertIn("Welcome, Alex", output["subject"])

    def test_email_node_fails_when_recipient_is_missing(self):
        self.email_node.configuration = {"subject": "Hi", "body": "Body"}
        self.email_node.save(update_fields=["configuration"])

        response = self._run({"name": "Alex"})

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["status"], "failed")
        self.assertIn("recipient", response.data["error"])
        self.assertEqual(len(mail.outbox), 0)
