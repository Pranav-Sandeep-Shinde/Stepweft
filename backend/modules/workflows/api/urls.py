from django.urls import include, path

from .views import (
    WorkflowActivateView,
    WorkflowDeactivateView,
    WorkflowDetailView,
    WorkflowGraphView,
    WorkflowListCreateView,
    WorkflowPublishView,
    WorkflowSnapshotDetailView,
    WorkflowSnapshotListCreateView,
    WorkflowSnapshotRestoreView,
)

urlpatterns = [
    path("", WorkflowListCreateView.as_view(), name="workflow-list"),
    path("<uuid:workflow_id>/", WorkflowDetailView.as_view(), name="workflow-detail"),
    path("<uuid:workflow_id>/publish/", WorkflowPublishView.as_view(), name="workflow-publish"),
    path("<uuid:workflow_id>/activate/", WorkflowActivateView.as_view(), name="workflow-activate"),
    path("<uuid:workflow_id>/deactivate/", WorkflowDeactivateView.as_view(), name="workflow-deactivate"),
    path("<uuid:workflow_id>/graph/", WorkflowGraphView.as_view(), name="workflow-graph"),
    path("<uuid:workflow_id>/snapshots/", WorkflowSnapshotListCreateView.as_view(), name="workflow-snapshot-list"),
    path("<uuid:workflow_id>/snapshots/<uuid:snapshot_id>/", WorkflowSnapshotDetailView.as_view(), name="workflow-snapshot-detail"),
    path("<uuid:workflow_id>/snapshots/<uuid:snapshot_id>/restore/", WorkflowSnapshotRestoreView.as_view(), name="workflow-snapshot-restore"),
    path("<uuid:workflow_id>/executions/", include("modules.executions.api.urls")),
]
