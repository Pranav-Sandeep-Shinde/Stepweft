"""Validation for workflow graph definitions.

This is a small, backend-authoritative guardrail used by graph save and
execution preflight. It intentionally validates only the execution model that
Stepweft currently supports (linear/branching DAG with explicit condition
handles) rather than pretending to support arbitrary cycles or parallel joins.
"""
from __future__ import annotations

from dataclasses import dataclass

SUPPORTED_NODE_TYPES = {
    "manual_trigger",
    "http_request",
    "condition",
    "email_send",
}
CONDITION_HANDLES = {"true", "false"}


class GraphValidationError(ValueError):
    """Raised when a graph cannot be saved or executed safely."""


def serialize_graph(nodes, edges) -> dict:
    """Convert ORM WorkflowNode / WorkflowEdge iterables into a JSON-safe graph dict."""
    payload_nodes = [
        {
            "id": str(node.pk),
            "node_type": node.node_type,
            "name": node.name,
            "configuration": node.configuration or {},
            "position_x": node.position_x,
            "position_y": node.position_y,
        }
        for node in nodes
    ]
    payload_edges = [
        {
            "id": str(edge.pk),
            "source_node_id": str(edge.source_node_id),
            "target_node_id": str(edge.target_node_id),
            "source_handle": edge.source_handle or "",
            "target_handle": edge.target_handle or "",
        }
        for edge in edges
    ]
    return {"nodes": payload_nodes, "edges": payload_edges}


@dataclass(frozen=True)
class GraphNode:
    id: str
    node_type: str
    name: str
    configuration: dict


@dataclass(frozen=True)
class GraphEdge:
    id: str | None
    source_node_id: str
    target_node_id: str
    source_handle: str
    target_handle: str


def validate_graph(nodes, edges):
    """Return normalized (nodes, edges) or raise GraphValidationError."""
    normalized_nodes: list[GraphNode] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(nodes):
        node_id = str(item.get("id") or "").strip()
        if not node_id:
            raise GraphValidationError(f"Node at position {index + 1} is missing an id.")
        if node_id in seen_ids:
            raise GraphValidationError(f"Duplicate node id '{node_id}'.")
        seen_ids.add(node_id)

        node_type = str(item.get("node_type") or "").strip()
        if node_type not in SUPPORTED_NODE_TYPES:
            allowed = ", ".join(sorted(SUPPORTED_NODE_TYPES))
            raise GraphValidationError(
                f"Node '{node_id}' has unsupported type '{node_type}'. Supported types: {allowed}."
            )

        name = str(item.get("name") or "").strip()
        if not name:
            raise GraphValidationError(f"Node '{node_id}' requires a name.")

        config = item.get("configuration") or {}
        if not isinstance(config, dict):
            raise GraphValidationError(f"Node '{node_id}' configuration must be a JSON object.")

        normalized_nodes.append(GraphNode(id=node_id, node_type=node_type, name=name, configuration=config))

    node_by_id = {node.id: node for node in normalized_nodes}
    normalized_edges: list[GraphEdge] = []
    incoming: dict[str, int] = {node_id: 0 for node_id in node_by_id}
    outgoing: dict[str, list[GraphEdge]] = {node_id: [] for node_id in node_by_id}

    for index, item in enumerate(edges):
        source_id = str(item.get("source_node_id") or "").strip()
        target_id = str(item.get("target_node_id") or "").strip()
        if source_id not in node_by_id or target_id not in node_by_id:
            raise GraphValidationError(
                f"Edge at position {index + 1} must reference nodes in this workflow graph payload."
            )
        if source_id == target_id:
            raise GraphValidationError(f"Node '{source_id}' cannot connect to itself.")

        edge = GraphEdge(
            id=str(item["id"]) if item.get("id") else None,
            source_node_id=source_id,
            target_node_id=target_id,
            source_handle=str(item.get("source_handle") or "").strip().lower(),
            target_handle=str(item.get("target_handle") or "").strip().lower(),
        )
        normalized_edges.append(edge)
        incoming[target_id] += 1
        outgoing[source_id].append(edge)

    # Condition edges must use explicit true/false handles when present.
    for node in normalized_nodes:
        if node.node_type != "condition":
            continue
        handles = [edge.source_handle for edge in outgoing[node.id] if edge.source_handle]
        invalid = sorted({h for h in handles if h not in CONDITION_HANDLES})
        if invalid:
            raise GraphValidationError(
                f"Condition node '{node.name}' has invalid outgoing handle(s): {', '.join(invalid)}. Use 'true' or 'false'."
            )
        # If handles are omitted we allow legacy single-path graphs; runtime keeps existing fallback.

    # Cycle detection (Kahn). Current engine executes DAG/branching paths only.
    indegree = dict(incoming)
    ready = [node_id for node_id, degree in indegree.items() if degree == 0]
    visited = 0
    while ready:
        current = ready.pop()
        visited += 1
        for edge in outgoing.get(current, []):
            indegree[edge.target_node_id] -= 1
            if indegree[edge.target_node_id] == 0:
                ready.append(edge.target_node_id)
    if normalized_nodes and visited != len(normalized_nodes):
        raise GraphValidationError("Workflow graph contains a cycle; cycles are not supported.")

    # Start-node sanity check: prefer manual trigger; otherwise require a root node.
    manual_triggers = [node for node in normalized_nodes if node.node_type == "manual_trigger"]
    if normalized_nodes and not manual_triggers:
        roots = [node_id for node_id, degree in incoming.items() if degree == 0]
        if not roots:
            raise GraphValidationError(
                "Workflow graph has no manual trigger and no root node to start execution."
            )

    return normalized_nodes, normalized_edges
