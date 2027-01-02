"""Tenant-safe workflow and graph operations."""

from django.db import transaction
from django.db.models import Max

from modules.organizations.application.organization_service import OrganizationService
from modules.organizations.application.rbac import (
    Role,
    require_membership,
)
from modules.workflows.models import Workflow, WorkflowEdge, WorkflowNode, WorkflowSnapshot

from .exceptions import InvalidWorkflowOperation, WorkflowAccessDenied, WorkflowNotFound
from .workflow_graph import GraphValidationError, serialize_graph, validate_graph

MUTATING_ROLES = {Role.OWNER, Role.ADMIN}
GRAPH_SCHEMA_VERSION = 1


class WorkflowService:
    """Application boundary for workflow definitions and their graphs.

    All reads and writes are scoped through organization membership so a caller
    cannot access a workflow by ID outside their tenant.
    """

    def __init__(self, organization_service=None):
        self.organization_service = organization_service or OrganizationService()

    def list_workflows(self, user, organization_id):
        require_membership(user, organization_id)
        return Workflow.objects.filter(organization_id=organization_id)

    @transaction.atomic
    def create_workflow(self, user, organization_id, *, name, description=""):
        membership = require_membership(user, organization_id)
        self._require_mutation_role(membership)
        cleaned_name = (name or "").strip()
        if not cleaned_name:
            raise InvalidWorkflowOperation("Workflow name is required.")
        workflow = Workflow(
            organization_id=organization_id,
            created_by=user,
            name=cleaned_name,
            description=description or "",
        )
        workflow.full_clean()
        workflow.save()
        return workflow

    def get_workflow(self, user, organization_id, workflow_id):
        require_membership(user, organization_id)
        return self._get_workflow(organization_id, workflow_id)

    def get_graph(self, user, organization_id, workflow_id):
        workflow = self.get_workflow(user, organization_id, workflow_id)
        nodes = WorkflowNode.objects.filter(workflow=workflow)
        edges = WorkflowEdge.objects.filter(source_node__workflow=workflow).select_related(
            "source_node", "target_node"
        )
        return workflow, nodes, edges

    @transaction.atomic
    def update_workflow(self, user, organization_id, workflow_id, *, name=None, description=None):
        membership = require_membership(user, organization_id)
        self._require_mutation_role(membership)
        workflow = self._get_workflow(organization_id, workflow_id)
        if name is not None:
            cleaned_name = name.strip()
            if not cleaned_name:
                raise InvalidWorkflowOperation("Workflow name is required.")
            workflow.name = cleaned_name
        if description is not None:
            workflow.description = description
        workflow.full_clean()
        workflow.save()
        return workflow

    @transaction.atomic
    def delete_workflow(self, user, organization_id, workflow_id):
        membership = require_membership(user, organization_id)
        self._require_mutation_role(membership)
        workflow = self._get_workflow(organization_id, workflow_id)
        workflow.delete()

    @transaction.atomic
    def replace_graph(self, user, organization_id, workflow_id, *, nodes, edges):
        """Replace a workflow's graph as a single tenant-scoped operation.

        The caller provides the full desired graph. Existing nodes/edges are
        removed and recreated so the persisted graph exactly matches the input.
        Edge endpoints are referenced by node IDs from the payload and must all
        belong to that payload.
        """
        membership = require_membership(user, organization_id)
        self._require_mutation_role(membership)
        workflow = self._get_workflow(organization_id, workflow_id)
        return self._replace_graph(workflow, nodes=nodes, edges=edges)

    def _replace_graph(self, workflow, *, nodes, edges):
        # Preserve legacy behavior: nodes may omit ids; generate stable ids before
        # validation so edge references and duplicate checks are deterministic.
        prepared_nodes = []
        for item in nodes:
            node = dict(item)
            if not node.get("id"):
                node["id"] = str(uuid.uuid4())
            prepared_nodes.append(node)
        try:
            normalized_nodes, normalized_edges = validate_graph(prepared_nodes, edges)
        except GraphValidationError as exc:
            raise InvalidWorkflowOperation(str(exc)) from exc

        WorkflowEdge.objects.filter(source_node__workflow=workflow).delete()
        WorkflowNode.objects.filter(workflow=workflow).delete()

        node_map = {}
        for item in normalized_nodes:
            node = WorkflowNode(
                id=item.id,
                workflow=workflow,
                node_type=item.node_type,
                name=item.name,
                configuration=item.configuration,
                position_x=next((n.get("position_x", 0) for n in nodes if str(n.get("id")) == item.id), 0),
                position_y=next((n.get("position_y", 0) for n in nodes if str(n.get("id")) == item.id), 0),
            )
            node.full_clean()
            node.save()
            node_map[str(node.pk)] = node

        created_edges = []
        for item in normalized_edges:
            source_node = node_map[item.source_node_id]
            target_node = node_map[item.target_node_id]
            edge = WorkflowEdge(
                id=item.id,
                source_node=source_node,
                target_node=target_node,
                source_handle=item.source_handle,
                target_handle=item.target_handle,
            )
            edge.full_clean()
            edge.save()
            created_edges.append(edge)

        return workflow, list(node_map.values()), created_edges

    def list_snapshots(self, user, organization_id, workflow_id):
        require_membership(user, organization_id)
        workflow = self._get_workflow(organization_id, workflow_id)
        return WorkflowSnapshot.objects.filter(workflow=workflow)

    @transaction.atomic
    def create_snapshot(self, user, organization_id, workflow_id):
        """Create an immutable checkpoint version of the saved draft (does not publish)."""
        membership = require_membership(user, organization_id)
        self._require_mutation_role(membership)
        workflow = self._lock_workflow(organization_id, workflow_id)
        graph = self._validated_draft_graph(workflow)
        return self._create_snapshot_record(workflow, user, graph)

    @transaction.atomic
    def publish_workflow(self, user, organization_id, workflow_id):
        """Validate the saved draft, freeze it as the next version, and mark it active."""
        membership = require_membership(user, organization_id)
        self._require_mutation_role(membership)
        workflow = self._lock_workflow(organization_id, workflow_id)
        graph = self._validated_draft_graph(workflow)
        if not graph["nodes"]:
            raise InvalidWorkflowOperation("Workflow has no nodes to publish.")
        snapshot = self._create_snapshot_record(workflow, user, graph)
        workflow.active_snapshot = snapshot
        workflow.save(update_fields=["active_snapshot", "updated_at"])
        return workflow, snapshot

    @transaction.atomic
    def activate_workflow(self, user, organization_id, workflow_id):
        membership = require_membership(user, organization_id)
        self._require_mutation_role(membership)
        workflow = self._get_workflow(organization_id, workflow_id)
        workflow.is_active = True
        workflow.save(update_fields=["is_active", "updated_at"])
        return workflow

    @transaction.atomic
    def deactivate_workflow(self, user, organization_id, workflow_id):
        membership = require_membership(user, organization_id)
        self._require_mutation_role(membership)
        workflow = self._get_workflow(organization_id, workflow_id)
        workflow.is_active = False
        workflow.save(update_fields=["is_active", "updated_at"])
        return workflow

    def _lock_workflow(self, organization_id, workflow_id):
        # Row lock serializes version assignment so concurrent snapshots cannot
        # compute the same Max(version) + 1 (unique constraint safety + clean UX).
        # No select_related here so select_for_update never locks outer-join tables.
        try:
            return Workflow.objects.select_for_update().get(
                pk=workflow_id, organization_id=organization_id
            )
        except Workflow.DoesNotExist as exc:
            raise WorkflowNotFound("Workflow not found.") from exc

    def _validated_draft_graph(self, workflow):
        nodes = list(WorkflowNode.objects.filter(workflow=workflow))
        edges = list(WorkflowEdge.objects.filter(source_node__workflow=workflow))
        graph = serialize_graph(nodes, edges)
        try:
            validate_graph(graph["nodes"], graph["edges"])
        except GraphValidationError as exc:
            raise InvalidWorkflowOperation(str(exc)) from exc
        return graph

    @staticmethod
    def _create_snapshot_record(workflow, user, graph):
        latest = WorkflowSnapshot.objects.filter(workflow=workflow).aggregate(Max("version"))["version__max"] or 0
        snapshot = WorkflowSnapshot(
            workflow=workflow,
            version=latest + 1,
            schema_version=GRAPH_SCHEMA_VERSION,
            name=workflow.name,
            description=workflow.description,
            graph=graph,
            created_by=user,
        )
        snapshot.full_clean()
        snapshot.save()
        return snapshot

    def get_snapshot(self, user, organization_id, workflow_id, snapshot_id):
        require_membership(user, organization_id)
        workflow = self._get_workflow(organization_id, workflow_id)
        try:
            return WorkflowSnapshot.objects.get(pk=snapshot_id, workflow=workflow)
        except WorkflowSnapshot.DoesNotExist as exc:
            raise WorkflowNotFound("Workflow snapshot not found.") from exc

    @transaction.atomic
    def restore_snapshot(self, user, organization_id, workflow_id, snapshot_id):
        membership = require_membership(user, organization_id)
        self._require_mutation_role(membership)
        workflow = self._get_workflow(organization_id, workflow_id)
        try:
            snapshot = WorkflowSnapshot.objects.select_for_update().get(pk=snapshot_id, workflow=workflow)
        except WorkflowSnapshot.DoesNotExist as exc:
            raise WorkflowNotFound("Workflow snapshot not found.") from exc

        graph = snapshot.graph or {}
        nodes = graph.get("nodes", [])
        edges = graph.get("edges", [])
        # restore metadata too
        workflow.name = snapshot.name
        workflow.description = snapshot.description
        workflow.full_clean()
        workflow.save(update_fields=["name", "description", "updated_at"])
        self._replace_graph(workflow, nodes=nodes, edges=edges)
        return workflow, snapshot

    @staticmethod
    def _require_mutation_role(membership):
        if membership.role not in MUTATING_ROLES:
            raise WorkflowAccessDenied(
                "Only owners and admins can modify workflows."
            )

    @staticmethod
    def _get_workflow(organization_id, workflow_id):
        try:
            return Workflow.objects.get(pk=workflow_id, organization_id=organization_id)
        except Workflow.DoesNotExist as exc:
            raise WorkflowNotFound("Workflow not found.") from exc
