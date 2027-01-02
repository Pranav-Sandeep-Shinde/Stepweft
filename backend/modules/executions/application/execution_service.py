import copy
import logging
from types import SimpleNamespace

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from modules.executions import tasks as execution_tasks
from modules.executions.models import NodeExecution, WorkflowExecution
from modules.organizations.application.rbac import (
    Role,
    can_manage_workflows,
    require_membership,
    require_role,
)
from modules.workflows.application.workflow_graph import (
    GraphValidationError,
    serialize_graph,
    validate_graph,
)
from modules.workflows.models import Workflow, WorkflowEdge, WorkflowNode, WorkflowSnapshot

from .engine import NodeExecutionError, execute_node
from .exceptions import (
    ExecutionAccessDenied,
    ExecutionNotFound,
    ExecutionQueueUnavailable,
    InvalidExecutionRequest,
)

MUTATING_ROLES = {Role.OWNER, Role.ADMIN}
logger = logging.getLogger(__name__)


class ExecutionService:
    def list_executions(self, user, organization_id, workflow_id):
        require_membership(user, organization_id)
        workflow = self._get_workflow(organization_id, workflow_id)
        return WorkflowExecution.objects.filter(workflow=workflow).select_related("workflow_snapshot")

    def get_execution(self, user, organization_id, workflow_id, execution_id):
        require_membership(user, organization_id)
        workflow = self._get_workflow(organization_id, workflow_id)
        try:
            return (
                WorkflowExecution.objects.select_related("workflow_snapshot")
                .prefetch_related("node_executions")
                .get(
                    pk=execution_id, workflow=workflow, organization_id=organization_id
                )
            )
        except WorkflowExecution.DoesNotExist as exc:
            raise ExecutionNotFound("Execution not found.") from exc

    @transaction.atomic
    def trigger_manual(self, user, organization_id, workflow_id, *, input_payload=None, run_async=None, snapshot_id=None):
        membership = require_membership(user, organization_id)
        if not can_manage_workflows(membership):
            require_role(membership, MUTATING_ROLES, "Only owners and admins can run workflows.")

        workflow = self._get_workflow(organization_id, workflow_id)
        if not workflow.is_active:
            raise InvalidExecutionRequest("Workflow is inactive. Activate it before starting new runs.")

        snapshot = None
        if snapshot_id is not None:
            snapshot = WorkflowSnapshot.objects.filter(pk=snapshot_id, workflow=workflow).first()
            if snapshot is None:
                raise ExecutionNotFound("Workflow snapshot not found.")
            raw_graph = copy.deepcopy(snapshot.graph or {})
            graph_nodes = [dict(item) for item in raw_graph.get("nodes", [])]
            graph_edges = [dict(item) for item in raw_graph.get("edges", [])]
            schema_version = snapshot.schema_version
        else:
            nodes = list(WorkflowNode.objects.filter(workflow=workflow))
            edges = list(WorkflowEdge.objects.filter(source_node__workflow=workflow))
            graph = serialize_graph(nodes, edges)
            graph_nodes, graph_edges = graph["nodes"], graph["edges"]
            schema_version = 1

        if not graph_nodes:
            raise InvalidExecutionRequest("Workflow has no nodes to execute.")
        try:
            validate_graph(graph_nodes, graph_edges)
        except GraphValidationError as exc:
            raise InvalidExecutionRequest(str(exc)) from exc

        should_run_async = getattr(settings, "STEPWEFT_ASYNC_EXECUTIONS", False) if run_async is None else run_async
        if should_run_async and not getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False):
            self._ensure_broker_available()

        execution = WorkflowExecution.objects.create(
            organization_id=organization_id,
            workflow=workflow,
            triggered_by=user,
            trigger_type=WorkflowExecution.TriggerType.MANUAL,
            status=WorkflowExecution.Status.QUEUED,
            workflow_snapshot=snapshot,
            graph_snapshot={"nodes": graph_nodes, "edges": graph_edges},
            schema_version=schema_version,
            input_payload=input_payload or {},
            enqueue_attempts=1 if should_run_async else 0,
        )

        if should_run_async:
            transaction.on_commit(lambda: self._enqueue_execution(execution.pk))
            return execution

        self._run(execution)
        execution.refresh_from_db()
        return execution

    def _ensure_broker_available(self):
        """Fail fast before creating an execution when broker cannot be reached."""
        try:
            connection = execution_tasks.run_workflow_execution.app.connection_for_write()
            try:
                connection.ensure_connection(max_retries=1, timeout=1)
            finally:
                connection.release()
        except Exception as exc:
            raise ExecutionQueueUnavailable(
                "Workflow executions are temporarily unavailable. Please try again."
            ) from exc

    def _enqueue_execution(self, execution_id):
        """Dispatch to Celery after commit; mark queued row failed if dispatch fails."""
        try:
            execution_tasks.run_workflow_execution.delay(str(execution_id))
        except Exception as exc:
            logger.exception("Failed to enqueue execution %s", execution_id)
            with transaction.atomic():
                execution = WorkflowExecution.objects.select_for_update().get(pk=execution_id)
                if execution.status == WorkflowExecution.Status.QUEUED:
                    execution.status = WorkflowExecution.Status.FAILED
                    execution.error = f"Could not queue execution: {exc}"
                    execution.finished_at = timezone.now()
                    execution.save(update_fields=["status", "error", "finished_at"])

    def run_execution(self, execution_id):
        """Claim and run a queued execution. Entry point for Celery workers."""
        try:
            execution = WorkflowExecution.objects.get(pk=execution_id)
        except WorkflowExecution.DoesNotExist as exc:
            raise ExecutionNotFound("Execution not found.") from exc

        return self._run(execution)

    @staticmethod
    def _materialize_run_graph(execution):
        """Build nodes/edges from the run's pinned graph_snapshot (not the mutable draft)."""
        graph = execution.graph_snapshot or {}
        if graph.get("nodes"):
            nodes = [
                SimpleNamespace(
                    pk=str(item["id"]),
                    node_type=item["node_type"],
                    name=item["name"],
                    configuration=item.get("configuration") or {},
                )
                for item in graph["nodes"]
            ]
            edges = [
                SimpleNamespace(
                    pk=item.get("id"),
                    source_node_id=str(item["source_node_id"]),
                    target_node_id=str(item["target_node_id"]),
                    source_handle=item.get("source_handle") or "",
                    target_handle=item.get("target_handle") or "",
                )
                for item in graph.get("edges", [])
            ]
            return nodes, edges

        # Fallback for legacy execution rows created before graph_snapshot existed.
        nodes = list(WorkflowNode.objects.filter(workflow_id=execution.workflow_id))
        edges = list(
            WorkflowEdge.objects.filter(source_node__workflow_id=execution.workflow_id)
            .select_related("source_node", "target_node")
        )
        return nodes, edges

    def _run(self, execution: WorkflowExecution, nodes=None, edges=None):
        # Atomic claim prevents duplicate runners (e.g. overlapping async threads)
        # from executing the same queued row twice.
        claimed = WorkflowExecution.objects.filter(
            pk=execution.pk, status=WorkflowExecution.Status.QUEUED
        ).update(status=WorkflowExecution.Status.RUNNING, started_at=timezone.now())
        if not claimed:
            execution.refresh_from_db()
            return execution
        execution.status = WorkflowExecution.Status.RUNNING
        execution.started_at = timezone.now()

        if nodes is None or edges is None:
            nodes, edges = self._materialize_run_graph(execution)
        live_node_map = {
            str(item.pk): item
            for item in WorkflowNode.objects.filter(workflow_id=execution.workflow_id)
        }

        try:
            self._validate_execution_graph(nodes, edges)
        except InvalidExecutionRequest as exc:
            execution.status = WorkflowExecution.Status.FAILED
            execution.error = str(exc)
            execution.finished_at = timezone.now()
            execution.output = {}
            execution.save(update_fields=["status", "error", "finished_at", "output"])
            return execution

        node_by_id = {str(n.pk): n for n in nodes}
        outgoing = {}
        for e in edges:
            outgoing.setdefault(str(e.source_node_id), []).append(e)

        # Determine start nodes: manual_trigger nodes, else nodes with no incoming edges.
        incoming_ids = {str(e.target_node_id) for e in edges}
        start_nodes = [n for n in nodes if n.node_type == "manual_trigger"]
        if not start_nodes:
            start_nodes = [n for n in nodes if str(n.pk) not in incoming_ids]
        if not start_nodes:
            start_nodes = nodes[:1]

        context = {"input": execution.input_payload or {}, "nodes": {}}
        visited = 0
        max_steps = max(20, len(nodes) * 5)
        queue = [str(n.pk) for n in start_nodes]
        final_output = {}
        failed = False

        while queue and visited < max_steps:
            current_id = queue.pop(0)
            node = node_by_id.get(current_id)
            if node is None:
                continue
            visited += 1

            node_exec = NodeExecution.objects.create(
                execution=execution,
                node=live_node_map.get(str(node.pk)),
                node_id_snapshot=node.pk,
                node_type=node.node_type,
                node_name=node.name,
                status=NodeExecution.Status.RUNNING,
                input_data=context.get("input", {}),
                started_at=timezone.now(),
            )
            try:
                output = execute_node(node, context)
                node_exec.status = NodeExecution.Status.SUCCEEDED
                node_exec.output_data = output if isinstance(output, dict) else {"value": output}
                node_exec.finished_at = timezone.now()
                node_exec.save(update_fields=["status", "output_data", "finished_at"])
            except NodeExecutionError as exc:
                node_exec.status = NodeExecution.Status.FAILED
                node_exec.error = str(exc)
                node_exec.finished_at = timezone.now()
                node_exec.save(update_fields=["status", "error", "finished_at"])
                execution.status = WorkflowExecution.Status.FAILED
                execution.error = str(exc)
                execution.finished_at = timezone.now()
                execution.output = {"failed_node": node.name}
                execution.save(update_fields=["status", "error", "finished_at", "output"])
                failed = True
                break
            except Exception as exc:
                node_exec.status = NodeExecution.Status.FAILED
                node_exec.error = f"Unexpected error: {exc}"
                node_exec.finished_at = timezone.now()
                node_exec.save(update_fields=["status", "error", "finished_at"])
                execution.status = WorkflowExecution.Status.FAILED
                execution.error = str(exc)
                execution.finished_at = timezone.now()
                execution.output = {"failed_node": node.name}
                execution.save(update_fields=["status", "error", "finished_at", "output"])
                failed = True
                break

            context["nodes"][str(node.pk)] = node_exec.output_data
            context["last"] = node_exec.output_data
            final_output[node.name] = node_exec.output_data

            next_edges = outgoing.get(current_id, [])
            if node.node_type == "condition":
                result = bool((node_exec.output_data or {}).get("result"))
                wanted = "true" if result else "false"
                # Prefer matching handle; if no handles used, fall back to first/second by convention.
                matched = [e for e in next_edges if (e.source_handle or "").lower() == wanted]
                if not matched and next_edges:
                    # no explicit handles: take all for true, none for false
                    matched = next_edges if result else []
                for e in matched:
                    queue.append(str(e.target_node_id))
            else:
                for e in next_edges:
                    queue.append(str(e.target_node_id))

        if failed:
            return execution

        if visited >= max_steps:
            execution.status = WorkflowExecution.Status.FAILED
            execution.error = "Execution exceeded maximum step limit (possible cycle)."
            execution.finished_at = timezone.now()
            execution.output = final_output
            execution.save(update_fields=["status", "error", "finished_at", "output"])
            return execution

        execution.status = WorkflowExecution.Status.SUCCEEDED
        execution.finished_at = timezone.now()
        execution.output = final_output
        execution.save(update_fields=["status", "finished_at", "output"])
        return execution

    @staticmethod
    def _validate_execution_graph(nodes, edges):
        payload_nodes = [
            {
                "id": str(node.pk),
                "node_type": node.node_type,
                "name": node.name,
                "configuration": node.configuration or {},
            }
            for node in nodes
        ]
        payload_edges = [
            {
                "id": str(edge.pk),
                "source_node_id": str(edge.source_node_id),
                "target_node_id": str(edge.target_node_id),
                "source_handle": edge.source_handle,
                "target_handle": edge.target_handle,
            }
            for edge in edges
        ]
        try:
            validate_graph(payload_nodes, payload_edges)
        except GraphValidationError as exc:
            raise InvalidExecutionRequest(str(exc)) from exc

    @staticmethod
    def _get_workflow(organization_id, workflow_id):
        try:
            return Workflow.objects.get(pk=workflow_id, organization_id=organization_id)
        except Workflow.DoesNotExist as exc:
            raise ExecutionNotFound("Workflow not found.") from exc
