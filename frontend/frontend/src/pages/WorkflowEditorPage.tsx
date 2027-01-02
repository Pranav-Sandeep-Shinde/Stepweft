import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import ReactFlow, {
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  addEdge,
  useEdgesState,
  useNodesState,
  type Connection,
  type Edge,
  type Node,
} from 'reactflow';
import 'reactflow/dist/style.css';
import { orgs, workflows } from '../api/endpoints';
import type { WorkflowExecution, WorkflowNode, WorkflowSnapshot } from '../types';
import { Drawer } from '../components/Drawer';
import { Icon } from '../components/Icons';
import { Modal } from '../components/Modal';
import { StatusBadge } from '../components/StatusBadge';
import { useToast } from '../components/Toast';
import { nodeMeta, nodeTypes, type WorkflowNodeData } from '../components/flow/WorkflowNodeCard';
import { durationBetween, errorMessage, formatDateTime, relativeTime, uid } from '../lib/format';

type Tab = 'editor' | 'runs' | 'snapshots';

const NODE_TEMPLATES: Record<string, { label: string; config: Record<string, any> }> = {
  manual_trigger: { label: 'Manual trigger', config: {} },
  http_request: {
    label: 'HTTP request',
    config: { method: 'GET', url: 'https://jsonplaceholder.typicode.com/todos/1', headers: {}, body: {} },
  },
  condition: { label: 'Condition', config: { left: { from: 'input.value' }, operator: 'equals', right: '' } },
  email_send: {
    label: 'Send email',
    config: {
      to: '{{input.email}}',
      subject: 'Welcome, {{input.name}}',
      body: 'Hi {{input.name}},\n\nThanks for joining Stepweft!\n\n— The team',
      from_email: '',
      content_type: 'plain',
    },
  },
};

const PALETTE = ['manual_trigger', 'http_request', 'condition', 'email_send'] as const;

function toRfNodes(nodes: WorkflowNode[]): Node<WorkflowNodeData>[] {
  return nodes.map((node) => ({
    id: String(node.id),
    position: { x: node.position_x ?? 0, y: node.position_y ?? 0 },
    data: { label: node.name, node_type: node.node_type, config: node.configuration ?? {} },
    type: 'workflowNode',
  }));
}

function toRfEdges(edges: { id?: string; source_node_id: string; target_node_id: string; source_handle?: string; target_handle?: string }[]): Edge[] {
  return edges.map((edge, index) => ({
    id: edge.id || `edge-${edge.source_node_id}-${edge.target_node_id}-${index}`,
    source: edge.source_node_id,
    target: edge.target_node_id,
    sourceHandle: edge.source_handle || undefined,
    targetHandle: edge.target_handle || undefined,
  }));
}

function fromRfNodes(nodes: Node<WorkflowNodeData>[]): WorkflowNode[] {
  return nodes.map((node) => ({
    id: node.id,
    node_type: node.data.node_type,
    name: node.data.label,
    configuration: node.data.config || {},
    position_x: node.position.x,
    position_y: node.position.y,
  }));
}

function fromRfEdges(edges: Edge[]) {
  return edges.map((edge) => ({
    id: edge.id,
    source_node_id: edge.source,
    target_node_id: edge.target,
    source_handle: edge.sourceHandle || '',
    target_handle: edge.targetHandle || '',
  }));
}

function graphSignature(nodes: Node<WorkflowNodeData>[], edges: Edge[]): string {
  return JSON.stringify({ nodes: fromRfNodes(nodes), edges: fromRfEdges(edges) });
}

function graphContentKey(
  graphNodes: WorkflowNode[],
  graphEdges: { source_node_id: string; target_node_id: string; source_handle?: string; target_handle?: string }[],
): string {
  const ns = graphNodes
    .map((n) => ({
      id: String(n.id ?? ''),
      node_type: n.node_type,
      name: n.name,
      configuration: n.configuration || {},
    }))
    .sort((a, b) => a.id.localeCompare(b.id));
  const es = graphEdges
    .map((e) => ({
      source_node_id: String(e.source_node_id),
      target_node_id: String(e.target_node_id),
      source_handle: e.source_handle || '',
      target_handle: e.target_handle || '',
    }))
    .sort((a, b) =>
      `${a.source_node_id}|${a.target_node_id}|${a.source_handle}`.localeCompare(
        `${b.source_node_id}|${b.target_node_id}|${b.source_handle}`,
      ),
    );
  return JSON.stringify({ nodes: ns, edges: es });
}

export default function WorkflowEditorPage() {
  const { orgId, workflowId } = useParams();
  const oid = Number(orgId);
  const wid = workflowId || '';
  const qc = useQueryClient();
  const nav = useNavigate();
  const toast = useToast();

  const [tab, setTab] = useState<Tab>('editor');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedExecId, setSelectedExecId] = useState<string | null>(null);
  const [preview, setPreview] = useState<WorkflowSnapshot | null>(null);
  const [restoreTarget, setRestoreTarget] = useState<WorkflowSnapshot | null>(null);
  const [publishOpen, setPublishOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleteConfirm, setDeleteConfirm] = useState('');
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [runPayload, setRunPayload] = useState('{\n  "name": "Alex",\n  "email": "alex@example.com",\n  "value": "hello"\n}');
  const [configDraft, setConfigDraft] = useState('');
  const [configValid, setConfigValid] = useState(true);
  const [savedSignature, setSavedSignature] = useState('');

  const org = useQuery({ queryKey: ['org', oid], queryFn: () => orgs.get(oid), enabled: !!oid });
  const wf = useQuery({ queryKey: ['workflow', oid, wid], queryFn: () => workflows.get(oid, wid), enabled: !!oid && !!wid });
  const graph = useQuery({ queryKey: ['graph', oid, wid], queryFn: () => workflows.graph(oid, wid), enabled: !!oid && !!wid });
  const snaps = useQuery({ queryKey: ['snapshots', oid, wid], queryFn: () => workflows.snapshots(oid, wid), enabled: !!oid && !!wid });
  const execs = useQuery({
    queryKey: ['executions', oid, wid],
    queryFn: () => workflows.executions(oid, wid),
    enabled: !!oid && !!wid,
    refetchInterval: (query) =>
      (query.state.data || []).some((item) => item.status === 'queued' || item.status === 'running') ? 2000 : false,
  });
  const execDetail = useQuery({
    queryKey: ['execution', oid, wid, selectedExecId],
    queryFn: () => workflows.execution(oid, wid, selectedExecId as string),
    enabled: !!oid && !!wid && !!selectedExecId,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === 'queued' || status === 'running' ? 1000 : false;
    },
  });

  const [nodes, setNodes, onNodesChange] = useNodesState<WorkflowNodeData>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState([]);

  useEffect(() => {
    if (wf.data) {
      setName(wf.data.name);
      setDescription(wf.data.description || '');
    }
  }, [wf.data]);

  useEffect(() => {
    if (!graph.data) return;
    const nextNodes = toRfNodes(graph.data.nodes || []);
    const nextEdges = toRfEdges(graph.data.edges || []);
    setNodes(nextNodes);
    setEdges(nextEdges);
    setSavedSignature(graphSignature(nextNodes, nextEdges));
  }, [graph.data, setNodes, setEdges]);

  const selectedNode = nodes.find((node) => node.id === selectedId) || null;
  const currentSignature = useMemo(() => graphSignature(nodes, edges), [nodes, edges]);
  const dirty = !!graph.data && currentSignature !== savedSignature;
  const isActive = wf.data?.is_active ?? true;
  const activeSnapshot = useMemo(
    () => (snaps.data || []).find((s) => s.id === wf.data?.active_snapshot_id) || null,
    [snaps.data, wf.data?.active_snapshot_id],
  );
  const nextVersionNumber = useMemo(
    () => (snaps.data || []).reduce((max, s) => Math.max(max, s.version), 0) + 1,
    [snaps.data],
  );
  const draftDiffersFromPublished = useMemo(() => {
    if (!activeSnapshot) return false;
    const canvasKey = graphContentKey(fromRfNodes(nodes), fromRfEdges(edges));
    const publishedKey = graphContentKey(activeSnapshot.graph?.nodes || [], activeSnapshot.graph?.edges || []);
    return canvasKey !== publishedKey;
  }, [activeSnapshot, nodes, edges]);

  useEffect(() => {
    if (!selectedNode) {
      setConfigDraft('');
      setConfigValid(true);
      return;
    }
    setConfigDraft(JSON.stringify(selectedNode.data.config ?? {}, null, 2));
    setConfigValid(true);
    // Reset the draft only when the selection changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId]);

  useEffect(() => {
    const execution = execDetail.data;
    if (!execution || tab !== 'runs') return;
    const statusByName: Record<string, string> = {};
    (execution.node_executions || []).forEach((nodeExec) => {
      statusByName[nodeExec.node_name] = nodeExec.status;
    });
    setNodes((current) =>
      current.map((node) => ({ ...node, data: { ...node.data, runStatus: statusByName[node.data.label] } })),
    );
  }, [execDetail.data, tab, setNodes]);

  useEffect(() => {
    if (tab === 'runs' && !selectedExecId && execs.data?.length) {
      setSelectedExecId(execs.data[0].id);
    }
  }, [tab, selectedExecId, execs.data]);

  const saveGraph = useMutation({
    mutationFn: () => workflows.saveGraph(oid, wid, { nodes: fromRfNodes(nodes), edges: fromRfEdges(edges) }),
    onSuccess: (data) => {
      const nextNodes = toRfNodes(data.nodes || []);
      const nextEdges = toRfEdges(data.edges || []);
      setNodes(nextNodes);
      setEdges(nextEdges);
      setSavedSignature(graphSignature(nextNodes, nextEdges));
      toast.success('Graph saved', 'Your nodes and connections are persisted.');
    },
    onError: (err: unknown) => toast.error('Could not save graph', errorMessage(err, 'Please try again.')),
  });

  const saveMeta = useMutation({
    mutationFn: () => workflows.update(oid, wid, { name: name.trim(), description }),
    onSuccess: async (updated) => {
      setName(updated.name);
      setDescription(updated.description || '');
      setDetailsOpen(false);
      toast.success('Details saved', 'Workflow name and description updated.');
      await Promise.all([
        qc.invalidateQueries({ queryKey: ['workflow', oid, wid] }),
        qc.invalidateQueries({ queryKey: ['workflows', oid] }),
      ]);
    },
    onError: (err: unknown) => toast.error('Could not update workflow', errorMessage(err, 'Please try again.')),
  });

  const removeWorkflow = useMutation({
    mutationFn: () => workflows.remove(oid, wid),
    onSuccess: async () => {
      toast.success('Workflow deleted');
      setDeleteOpen(false);
      setDeleteConfirm('');
      await qc.invalidateQueries({ queryKey: ['workflows', oid] });
      nav(`/orgs/${oid}`);
    },
    onError: (err: unknown) => toast.error('Could not delete workflow', errorMessage(err, 'Please try again.')),
  });

  const createSnap = useMutation({
    mutationFn: () => workflows.createSnapshot(oid, wid),
    onSuccess: async (snapshot) => {
      toast.success('Snapshot created', `Version ${snapshot.version} captured.`);
      await qc.invalidateQueries({ queryKey: ['snapshots', oid, wid] });
    },
    onError: (err: unknown) => toast.error('Could not create snapshot', errorMessage(err, 'Please try again.')),
  });

  const restoreSnap = useMutation({
    mutationFn: (snapshotId: string) => workflows.restoreSnapshot(oid, wid, snapshotId),
    onSuccess: async (data) => {
      const nextNodes = toRfNodes(data.nodes || []);
      const nextEdges = toRfEdges(data.edges || []);
      setNodes(nextNodes);
      setEdges(nextEdges);
      setSavedSignature(graphSignature(nextNodes, nextEdges));
      setPreview(null);
      setRestoreTarget(null);
      setName(data.workflow?.name ?? name);
      setDescription(data.workflow?.description ?? description);
      toast.success('Snapshot restored', 'The graph was replaced atomically.');
      setTab('editor');
      await Promise.all([
        qc.invalidateQueries({ queryKey: ['workflow', oid, wid] }),
        qc.invalidateQueries({ queryKey: ['snapshots', oid, wid] }),
      ]);
    },
    onError: (err: unknown) => toast.error('Could not restore snapshot', errorMessage(err, 'Please try again.')),
  });

  const publishWorkflow = useMutation({
    mutationFn: async () => {
      // Publishing freezes the saved draft; flush unsaved canvas edits first so
      // what gets published matches what the user sees on the canvas.
      if (dirty) {
        const saved = await workflows.saveGraph(oid, wid, {
          nodes: fromRfNodes(nodes),
          edges: fromRfEdges(edges),
        });
        const nextNodes = toRfNodes(saved.nodes || []);
        const nextEdges = toRfEdges(saved.edges || []);
        setNodes(nextNodes);
        setEdges(nextEdges);
        setSavedSignature(graphSignature(nextNodes, nextEdges));
      }
      return workflows.publish(oid, wid);
    },
    onSuccess: async ({ snapshot }) => {
      setPublishOpen(false);
      toast.success(`Published v${snapshot.version}`, `Active published version is now v${snapshot.version}. Earlier versions are unchanged.`);
      await Promise.all([
        qc.invalidateQueries({ queryKey: ['workflow', oid, wid] }),
        qc.invalidateQueries({ queryKey: ['workflows', oid] }),
        qc.invalidateQueries({ queryKey: ['snapshots', oid, wid] }),
      ]);
    },
    onError: (err: unknown) => toast.error('Could not publish version', errorMessage(err, 'Check that the graph is valid and has at least one node.')),
  });

  const toggleActive = useMutation({
    mutationFn: (nextActive: boolean) =>
      nextActive ? workflows.activate(oid, wid) : workflows.deactivate(oid, wid),
    onSuccess: async (updated) => {
      toast.success(
        updated.is_active ? 'Workflow activated' : 'Workflow deactivated',
        updated.is_active
          ? 'New draft and published runs are allowed.'
          : 'New runs are blocked. Runs already queued or running will still finish.',
      );
      await qc.invalidateQueries({ queryKey: ['workflow', oid, wid] });
    },
    onError: (err: unknown) => toast.error('Could not change workflow status', errorMessage(err, 'Please try again.')),
  });

  const runWorkflow = useMutation({
    mutationFn: async (options?: { snapshotId?: string | null }) => {
      const snapshotId = options?.snapshotId ?? null;
      let payload: any = {};
      if (runPayload.trim()) {
        try {
          payload = JSON.parse(runPayload);
        } catch {
          throw new Error('Run payload must be valid JSON before running.');
        }
      }
      // Draft runs flush canvas edits so they match the canvas. Published / specific
      // version runs deliberately ignore dirty draft edits and never touch the draft.
      if (!snapshotId && dirty) {
        const saved = await workflows.saveGraph(oid, wid, {
          nodes: fromRfNodes(nodes),
          edges: fromRfEdges(edges),
        });
        const nextNodes = toRfNodes(saved.nodes || []);
        const nextEdges = toRfEdges(saved.edges || []);
        setNodes(nextNodes);
        setEdges(nextEdges);
        setSavedSignature(graphSignature(nextNodes, nextEdges));
      }
      return workflows.run(oid, wid, payload, snapshotId);
    },
    onSuccess: async (execution: WorkflowExecution) => {
      setSelectedExecId(execution.id);
      setPreview(null);
      setTab('runs');
      const pinLabel = execution.version != null ? `snapshot v${execution.version}` : 'pinned draft';
      if (execution.status === 'succeeded') {
        toast.success('Run succeeded', `Executed ${pinLabel}. Open the run details to inspect node outputs.`);
      } else if (execution.status === 'queued' || execution.status === 'running') {
        toast.info('Run queued', `Pinned to ${pinLabel}. Waiting for a background worker; results update automatically.`);
      } else {
        toast.error(`Run ${execution.status}`, execution.error || 'Inspect the run details for the failing node.');
      }
      await qc.invalidateQueries({ queryKey: ['executions', oid, wid] });
    },
    onError: (err: unknown) => toast.error('Could not start run', errorMessage(err, 'Please check the workflow graph and that it is active.')),
  });

  const onConnect = useCallback(
    (connection: Connection) => setEdges((current) => addEdge({ ...connection, id: uid() }, current)),
    [setEdges],
  );

  const addNode = (type: string) => {
    const template = NODE_TEMPLATES[type];
    if (!template) return;
    const id = uid();
    const count = nodes.filter((node) => node.data.node_type === type).length + 1;
    const node: Node<WorkflowNodeData> = {
      id,
      position: { x: 150 + (nodes.length % 3) * 40, y: 90 + nodes.length * 135 },
      data: {
        label: `${template.label} ${count}`,
        node_type: type,
        config: JSON.parse(JSON.stringify(template.config)),
      },
      type: 'workflowNode',
    };
    setNodes((current) => [...current, node]);
    setSelectedId(id);
  };

  const updateSelected = (patch: Partial<WorkflowNodeData>) => {
    if (!selectedId) return;
    setNodes((current) => current.map((node) => (node.id === selectedId ? { ...node, data: { ...node.data, ...patch } } : node)));
  };

  const applyConfig = (config: Record<string, any>) => {
    updateSelected({ config });
    setConfigDraft(JSON.stringify(config, null, 2));
    setConfigValid(true);
  };

  const applyConfigText = (text: string) => {
    setConfigDraft(text);
    if (!text.trim()) {
      setConfigValid(false);
      return;
    }
    try {
      const parsed = JSON.parse(text);
      const isObject = parsed && typeof parsed === 'object' && !Array.isArray(parsed);
      setConfigValid(!!isObject);
      if (isObject) updateSelected({ config: parsed });
    } catch {
      setConfigValid(false);
    }
  };

  const changeType = (type: string) => {
    const template = NODE_TEMPLATES[type] ?? { label: type, config: {} };
    const config = JSON.parse(JSON.stringify(template.config));
    updateSelected({ node_type: type, config });
    setConfigDraft(JSON.stringify(config, null, 2));
    setConfigValid(true);
  };

  const deleteSelected = () => {
    if (!selectedId) return;
    setNodes((current) => current.filter((node) => node.id !== selectedId));
    setEdges((current) => current.filter((edge) => edge.source !== selectedId && edge.target !== selectedId));
    setSelectedId(null);
  };

  const applyHttpPreset = (url: string) => {
    if (!selectedNode) return;
    applyConfig({ method: 'GET', url, headers: {}, body: {} });
  };

  const applyEmailPreset = (kind: 'welcome' | 'notification') => {
    if (!selectedNode) return;
    const presets = {
      welcome: {
        to: '{{input.email}}',
        subject: 'Welcome, {{input.name}}',
        body: 'Hi {{input.name}},\n\nThanks for joining Stepweft! We are glad you are here.\n\n— The team',
        from_email: '',
        content_type: 'plain',
      },
      notification: {
        to: '{{input.email}}',
        subject: 'Stepweft alert: {{input.title}}',
        body: 'Hello,\n\n{{input.message}}\n\nThis notification was generated by a Stepweft workflow.',
        from_email: '',
        content_type: 'plain',
      },
    };
    applyConfig(presets[kind]);
  };

  const execution = execDetail.data;
  const selectedMeta = selectedNode ? nodeMeta(selectedNode.data.node_type) : null;

  return (
    <div className="editor-page">
      <header className="editor-topbar">
        <Link to={`/orgs/${oid}`} className="icon-btn" aria-label="Back to workspace">
          <Icon name="arrowLeft" size={18} />
        </Link>
        <div className="editor-identity">
          <div className="editor-crumbs">
            <Link to="/">Workspaces</Link>
            <span>/</span>
            <Link to={`/orgs/${oid}`}>{org.data?.name ?? 'Workspace'}</Link>
            <span>/</span>
            <span>Workflow</span>
          </div>
          <div className="editor-title-row" style={{ flexWrap: 'wrap' }}>
            <span className="editor-title">{name || wf.data?.name || 'Workflow'}</span>
            <span className={`editor-save-state ${dirty ? 'dirty' : ''}`}>
              {saveGraph.isPending ? (
                <><span className="spinner" style={{ width: 12, height: 12, borderWidth: 1.5 }} /> Saving…</>
              ) : dirty ? (
                <><Icon name="circle" size={7} /> Unsaved changes</>
              ) : (
                <><Icon name="check" size={12} /> All changes saved</>
              )}
            </span>
            {!isActive && <span className="badge danger" title="Inactive workflows cannot start new runs">Inactive</span>}
            {activeSnapshot ? (
              <span className="badge info" title="Active published version">Published v{activeSnapshot.version}</span>
            ) : (
              <span className="badge" title="Publish to make a version available to Run published">Not published</span>
            )}
            {activeSnapshot && draftDiffersFromPublished && (
              <span className="badge warn" title="Draft graph differs from the active published version. Publish to promote it.">Draft differs</span>
            )}
          </div>
        </div>
        <div className="editor-actions">
          <div className="tabs" role="tablist" aria-label="Editor sections">
            <button type="button" role="tab" aria-selected={tab === 'editor'} className={`tab ${tab === 'editor' ? 'active' : ''}`} onClick={() => setTab('editor')}>
              <Icon name="workflow" size={13} /> Editor
            </button>
            <button type="button" role="tab" aria-selected={tab === 'runs'} className={`tab ${tab === 'runs' ? 'active' : ''}`} onClick={() => setTab('runs')}>
              <Icon name="history" size={13} /> Runs <span className="tab-count">{execs.data?.length ?? 0}</span>
            </button>
            <button type="button" role="tab" aria-selected={tab === 'snapshots'} className={`tab ${tab === 'snapshots' ? 'active' : ''}`} onClick={() => setTab('snapshots')}>
              <Icon name="camera" size={13} /> Snapshots <span className="tab-count">{snaps.data?.length ?? 0}</span>
            </button>
          </div>
          <span className="divider-v" />
          <button className="btn btn-sm" onClick={() => setDetailsOpen(true)} disabled={!wf.data}>
            <Icon name="settings" size={14} /> <span className="label">Details</span>
          </button>
          <button className="btn btn-primary btn-sm" onClick={() => saveGraph.mutate()} disabled={saveGraph.isPending || !graph.data}>
            <Icon name="save" size={15} /> <span className="label">Save graph</span>
          </button>
          <button
            className="btn btn-sm"
            onClick={() => setPublishOpen(true)}
            disabled={!graph.data || nodes.length === 0 || publishWorkflow.isPending}
            title={nodes.length === 0 ? 'Add at least one node before publishing' : 'Freeze draft as the next published version'}
          >
            <Icon name="layers" size={14} /> <span className="label">Publish</span>
          </button>
          <button
            className="btn btn-dark btn-sm"
            onClick={() => runWorkflow.mutate({ snapshotId: null })}
            disabled={runWorkflow.isPending || !isActive}
            title={!isActive ? 'Workflow is inactive — activate it in the Runs tab' : 'Save draft if needed, freeze it, and run it'}
          >
            <Icon name="play" size={14} /> <span className="label">{runWorkflow.isPending ? 'Running…' : 'Run draft'}</span>
          </button>
          <button
            className="btn btn-primary btn-sm"
            onClick={() => activeSnapshot && runWorkflow.mutate({ snapshotId: activeSnapshot.id })}
            disabled={!activeSnapshot || runWorkflow.isPending || !isActive}
            title={
              !isActive
                ? 'Workflow is inactive — activate it in the Runs tab'
                : activeSnapshot
                  ? `Run immutable published snapshot v${activeSnapshot.version} (ignores draft edits)`
                  : 'Publish a version first to run the published snapshot'
            }
          >
            <Icon name="play" size={14} /> <span className="label">Run {activeSnapshot ? `v${activeSnapshot.version}` : 'published'}</span>
          </button>
          <button className="icon-btn danger" onClick={() => setDeleteOpen(true)} aria-label="Delete workflow" title="Delete workflow">
            <Icon name="trash" size={17} />
          </button>
        </div>
      </header>

      {tab === 'editor' && (
        <div className="editor-body">
          <aside className="node-palette" aria-label="Node palette">
            <div className="palette-label">Add node</div>
            {PALETTE.map((type) => {
              const meta = nodeMeta(type);
              return (
                <button key={type} className="palette-btn" onClick={() => addNode(type)} disabled={!graph.data} title={`Add ${meta.label}`}>
                  <span className={`palette-icon ${meta.tone}`}><Icon name={meta.icon} size={16} /></span>
                  {meta.label}
                </button>
              );
            })}
            <div className="palette-spacer" />
            <div className="palette-hint">Click to add a node, then connect the handles.</div>
          </aside>

          <div className="canvas-shell">
            <div className="canvas-toolbar">
              <div className="canvas-chip">
                <Icon name="workflow" size={13} /> <strong>{nodes.length}</strong> nodes <span className="faint">·</span> <strong>{edges.length}</strong> edges
              </div>
              <div className="canvas-actions">
                <button className="btn btn-sm" onClick={() => createSnap.mutate()} disabled={createSnap.isPending || !graph.data || dirty} title={dirty ? 'Save the graph before creating a snapshot' : 'Create snapshot'}>
                  <Icon name="camera" size={14} /> Snapshot
                </button>
                <button className="btn btn-sm" onClick={() => saveGraph.mutate()} disabled={saveGraph.isPending || !dirty}>
                  <Icon name="save" size={14} /> Save
                </button>
              </div>
            </div>

            <ReactFlow
              nodes={nodes}
              edges={edges}
              nodeTypes={nodeTypes}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onConnect={onConnect}
              onNodeClick={(_: unknown, node: Node) => setSelectedId(node.id)}
              onPaneClick={() => setSelectedId(null)}
              defaultEdgeOptions={{ type: 'smoothstep' }}
              deleteKeyCode={['Backspace', 'Delete']}
              fitView
              fitViewOptions={{ padding: 0.3 }}
              proOptions={{ hideAttribution: true }}
            >
              <MiniMap
                pannable
                zoomable
                nodeColor={(node: Node) => {
                  const type = (node.data as WorkflowNodeData)?.node_type;
                  if (type === 'manual_trigger') return '#d3920f';
                  if (type === 'http_request') return '#0d9fb8';
                  if (type === 'email_send') return '#159467';
                  return '#7c5cf0';
                }}
              />
              <Controls />
              <Background variant={BackgroundVariant.Dots} gap={20} size={1} color="#c7d2e4" />
            </ReactFlow>

            {graph.isLoading && (
              <div className="canvas-empty">
                <div className="canvas-empty-card">
                  <div className="loading-inline" style={{ justifyContent: 'center' }}><span className="spinner" /> Loading graph…</div>
                </div>
              </div>
            )}

            {graph.isError && (
              <div className="canvas-empty">
                <div className="canvas-empty-card">
                  <span className="empty-icon"><Icon name="alert" size={22} /></span>
                  <h3>Could not load the graph</h3>
                  <p>Refresh the page, or check that the backend is running.</p>
                  <div className="canvas-empty-actions">
                    <button className="btn btn-sm" onClick={() => graph.refetch()}>Try again</button>
                  </div>
                </div>
              </div>
            )}

            {!!graph.data && !graph.isLoading && nodes.length === 0 && (
              <div className="canvas-empty">
                <div className="canvas-empty-card">
                  <span className="empty-icon"><Icon name="rocket" size={22} /></span>
                  <h3>Start your workflow</h3>
                  <p>Add a manual trigger to begin, then attach an HTTP request to call an API. Connect the nodes and save.</p>
                  <div className="canvas-empty-actions">
                    <button className="btn btn-primary btn-sm" onClick={() => addNode('manual_trigger')}><Icon name="bolt" size={14} /> Add trigger</button>
                    <button className="btn btn-sm" onClick={() => addNode('http_request')}><Icon name="globe" size={14} /> Add HTTP request</button>
                    <button className="btn btn-sm" onClick={() => addNode('email_send')}><Icon name="mail" size={14} /> Add email step</button>
                  </div>
                </div>
              </div>
            )}
          </div>

          <aside className="inspector" aria-label="Node inspector">
            <div className="inspector-head">
              <h3>{selectedNode ? 'Node inspector' : 'Inspector'}</h3>
              <p>{selectedNode ? 'Edit the name, type, and JSON configuration.' : 'Select a node on the canvas to configure it.'}</p>
            </div>
            <div className="inspector-body">
              {!selectedNode && (
                <div className="stack">
                  <div className="empty" style={{ padding: '26px 18px' }}>
                    <span className="empty-icon"><Icon name="sliders" size={20} /></span>
                    <div className="empty-title">Nothing selected</div>
                    <div className="empty-text">Click any node to open its configuration. Changes are local until you save the graph.</div>
                  </div>
                  <div className="inspector-section">
                    <div className="inspector-section-title">Node types</div>
                    <div className="stack" style={{ gap: 8 }}>
                      {PALETTE.map((type) => {
                        const meta = nodeMeta(type);
                        return (
                          <div key={type} className="row" style={{ gap: 10 }}>
                            <span className={`inspector-node-icon ${meta.tone}`} style={{ width: 30, height: 30, borderRadius: 8 }}><Icon name={meta.icon} size={14} /></span>
                            <div>
                              <div className="small" style={{ color: 'var(--text)', fontWeight: 700 }}>{meta.label}</div>
                              <div className="small">{meta.blurb}</div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                </div>
              )}

              {selectedNode && selectedMeta && (
                <>
                  <div className="inspector-node-head">
                    <span className={`inspector-node-icon ${selectedMeta.tone}`}><Icon name={selectedMeta.icon} size={17} /></span>
                    <div>
                      <strong>{selectedNode.data.label || selectedMeta.label}</strong>
                      <span>{selectedNode.data.node_type}</span>
                    </div>
                  </div>

                  <div className="divider" />

                  <div className="inspector-section">
                    <div className="inspector-section-title">Identity</div>
                    <div className="field">
                      <label htmlFor="node-name">Node name</label>
                      <input id="node-name" className="input" value={selectedNode.data.label} onChange={(event) => updateSelected({ label: event.target.value })} />
                    </div>
                    <div className="field">
                      <label htmlFor="node-type">Node type</label>
                      <select id="node-type" className="select" value={selectedNode.data.node_type} onChange={(event) => changeType(event.target.value)}>
                        <option value="manual_trigger">Manual trigger</option>
                        <option value="http_request">HTTP request</option>
                        <option value="condition">Condition</option>
                        <option value="email_send">Send email</option>
                      </select>
                    </div>
                  </div>

                  <div className="inspector-section">
                    <div className="config-toolbar">
                      <div className="inspector-section-title">Configuration (JSON)</div>
                      <span className={`config-status ${configValid ? 'valid' : 'invalid'}`}>
                        <span className="dot" /> {configValid ? 'Valid JSON' : 'Invalid JSON'}
                      </span>
                    </div>
                    <textarea
                      className="config-editor"
                      spellCheck={false}
                      value={configDraft}
                      onChange={(event) => applyConfigText(event.target.value)}
                    />
                    {selectedNode.data.node_type === 'http_request' && (
                      <>
                        <div className="config-preset">
                          <button className="chip" onClick={() => applyHttpPreset('https://jsonplaceholder.typicode.com/todos/1')}>JSONPlaceholder</button>
                          <button className="chip" onClick={() => applyHttpPreset('http://127.0.0.1:8000/api/v1/identity/csrf/')}>Local API</button>
                        </div>
                        <div className="config-hint">Fields: <span className="mono">method</span>, <span className="mono">url</span>, <span className="mono">headers</span>, <span className="mono">body</span>. The URL must include http:// or https://.</div>
                      </>
                    )}
                    {selectedNode.data.node_type === 'email_send' && (
                      <>
                        <div className="config-preset">
                          <button className="chip" onClick={() => applyEmailPreset('welcome')}>Welcome email</button>
                          <button className="chip" onClick={() => applyEmailPreset('notification')}>Notification</button>
                        </div>
                        <div className="config-hint">
                          Fields: <span className="mono">to</span>, <span className="mono">subject</span>, <span className="mono">body</span>, optional <span className="mono">from_email</span>, <span className="mono">cc</span>, <span className="mono">bcc</span>, <span className="mono">content_type</span> (plain/html).
                          Use{' '}
                          <span className="mono">{'{{input.email}}'}</span>,{' '}
                          <span className="mono">{'{{input.name}}'}</span>, or{' '}
                          <span className="mono">{'{{last.body.title}}'}</span> to insert run data.
                        </div>
                      </>
                    )}
                    {selectedNode.data.node_type === 'condition' && (
                      <div className="config-hint">
                        Fields: <span className="mono">left</span>, <span className="mono">operator</span> (equals, contains, gt, lt, exists), <span className="mono">right</span>. Route via the true/false handles. Use <span className="mono">{'{"from": "input.value"}'}</span> or <span className="mono">{'{{input.value}}'}</span> for dynamic values.
                      </div>
                    )}
                    {selectedNode.data.node_type === 'manual_trigger' && (
                      <div className="config-hint">A manual trigger needs no configuration. It passes your run payload to downstream nodes.</div>
                    )}
                  </div>

                  <div className="inspector-section">
                    <div className="inspector-section-title">Position</div>
                    <div className="kv">
                      <div className="kv-row"><span>X</span><strong className="mono">{Math.round(selectedNode.position.x)}</strong></div>
                      <div className="kv-row"><span>Y</span><strong className="mono">{Math.round(selectedNode.position.y)}</strong></div>
                      <div className="kv-row"><span>Node ID</span><strong className="mono">{selectedNode.id.slice(0, 8)}</strong></div>
                    </div>
                  </div>

                  <button className="btn btn-danger btn-sm" onClick={deleteSelected}>
                    <Icon name="trash" size={14} /> Delete node
                  </button>
                </>
              )}
            </div>
          </aside>
        </div>
      )}

      {tab !== 'editor' && (
        <div className="editor-scroll">
          {tab === 'runs' && (
            <div className="stack">
              <div className="section-head">
                <div>
                  <div className="section-title">Run history</div>
                  <div className="section-sub">Each run executes a frozen copy of its graph (draft or version), so later edits never change what ran.</div>
                </div>
                <div className="toolbar">
                  <button className="btn btn-sm" onClick={() => { qc.invalidateQueries({ queryKey: ['executions', oid, wid] }); if (selectedExecId) qc.invalidateQueries({ queryKey: ['execution', oid, wid, selectedExecId] }); }}>
                    <Icon name="refresh" size={14} /> Refresh
                  </button>
                  <button className="btn btn-primary btn-sm" onClick={() => runWorkflow.mutate({ snapshotId: null })} disabled={runWorkflow.isPending || !isActive}>
                    <Icon name="play" size={13} /> {runWorkflow.isPending ? 'Running…' : 'Run draft'}
                  </button>
                </div>
              </div>

              <div className="card">
                <div className="card-head">
                  <div>
                    <div className="card-title">Manual run</div>
                    <div className="card-sub">This JSON is passed to the manual trigger as the run payload.</div>
                  </div>
                  <div className="row" style={{ gap: 8 }}>
                    <span className="pill"><Icon name="bolt" size={12} /> manual_trigger</span>
                    <button
                      className="btn btn-sm"
                      onClick={() => toggleActive.mutate(!isActive)}
                      disabled={toggleActive.isPending || !wf.data}
                    >
                      <Icon name={isActive ? 'lock' : 'check'} size={13} />
                      {toggleActive.isPending ? 'Updating…' : isActive ? 'Deactivate' : 'Activate'}
                    </button>
                  </div>
                </div>
                <div className="card-body">
                  {!isActive && (
                    <div className="alert alert-info" style={{ marginBottom: 12 }}>
                      <Icon name="alert" size={15} />
                      <span>This workflow is <strong>inactive</strong>. New runs are blocked; runs already queued or running will still finish.</span>
                    </div>
                  )}
                  <div className="field">
                    <label htmlFor="run-payload">Input payload (JSON)</label>
                    <textarea
                      id="run-payload"
                      className="input mono"
                      rows={4}
                      spellCheck={false}
                      value={runPayload}
                      onChange={(event) => setRunPayload(event.target.value)}
                    />
                  </div>
                  <div className="alert alert-info" style={{ marginTop: 12 }}>
                    <Icon name="info" size={15} />
                    <span>
                      <strong>Run draft</strong> saves (if needed) and freezes your current draft.
                      {activeSnapshot
                        ? <> <strong>Run published v{activeSnapshot.version}</strong> runs only immutable snapshot v{activeSnapshot.version} — draft edits never affect it.</>
                        : <> Publish a version to enable running an immutable published snapshot.</>}
                    </span>
                  </div>
                  {dirty && activeSnapshot && (
                    <div className="muted small" style={{ marginTop: 8 }}>
                      You have unsaved canvas edits: they are saved for <strong>Run draft</strong> and ignored by <strong>Run published v{activeSnapshot.version}</strong>.
                    </div>
                  )}
                  <div className="row" style={{ justifyContent: 'flex-end', marginTop: 12, gap: 8 }}>
                    <button
                      className="btn btn-dark"
                      onClick={() => runWorkflow.mutate({ snapshotId: null })}
                      disabled={runWorkflow.isPending || !isActive}
                    >
                      <Icon name="play" size={14} /> {runWorkflow.isPending ? 'Starting…' : 'Run draft'}
                    </button>
                    <button
                      className="btn btn-primary"
                      onClick={() => activeSnapshot && runWorkflow.mutate({ snapshotId: activeSnapshot.id })}
                      disabled={!activeSnapshot || runWorkflow.isPending || !isActive}
                    >
                      <Icon name="play" size={14} /> {activeSnapshot ? `Run published v${activeSnapshot.version}` : 'Run published'}
                    </button>
                  </div>
                </div>
              </div>

              <div className="runs-layout">
                <div className="stack">
                  <div className="run-list">
                    {execs.isLoading && <div className="loading-inline"><span className="spinner" /> Loading runs…</div>}
                    {!execs.isLoading && (execs.data?.length ?? 0) === 0 && (
                      <div className="empty" style={{ padding: '26px 16px' }}>
                        <span className="empty-icon"><Icon name="history" size={20} /></span>
                        <div className="empty-title">No runs yet</div>
                        <div className="empty-text">Run the workflow to create your first execution.</div>
                      </div>
                    )}
                    {execs.data?.map((run) => (
                      <button
                        key={run.id}
                        className={`run-item ${selectedExecId === run.id ? 'active' : ''}`}
                        onClick={() => setSelectedExecId(run.id)}
                      >
                        <div className="run-item-top">
                          <div className="row" style={{ gap: 6 }}>
                            <strong>{run.trigger_type}</strong>
                            <span className={`badge ${run.version != null ? 'info' : ''}`}>
                              {run.version != null ? `v${run.version}` : 'Draft'}
                            </span>
                          </div>
                          <StatusBadge status={run.status} />
                        </div>
                        <div className="run-item-meta">{run.id.slice(0, 8)} · {relativeTime(run.created_at)}</div>
                      </button>
                    ))}
                  </div>
                </div>

                <div className="run-detail">
                  {!selectedExecId && (
                    <div className="loading-inline" style={{ margin: 'auto' }}>
                      <Icon name="info" size={15} /> Select a run to inspect it.
                    </div>
                  )}
                  {selectedExecId && execDetail.isLoading && (
                    <div className="loading-inline" style={{ margin: 'auto' }}><span className="spinner" /> Loading run…</div>
                  )}
                  {execution && (
                    <>
                      <div className="run-detail-head">
                        <div>
                          <div className="eyebrow muted">Execution</div>
                          <strong className="mono">{execution.id.slice(0, 8)}</strong>
                        </div>
                        <div className="row" style={{ gap: 8 }}>
                          <span className={`badge ${execution.version != null ? 'info' : ''}`}>
                            {execution.version != null ? `Published v${execution.version}` : 'Draft run'}
                          </span>
                          <StatusBadge status={execution.status} />
                        </div>
                      </div>

                      <div className="run-meta-grid">
                        <div className="run-meta-box"><span>Trigger</span><strong>{execution.trigger_type}</strong></div>
                        <div className="run-meta-box"><span>Started</span><strong>{formatDateTime(execution.started_at)}</strong></div>
                        <div className="run-meta-box"><span>Duration</span><strong>{durationBetween(execution.started_at, execution.finished_at)}</strong></div>
                      </div>
                      <div className="muted small">
                        {execution.version != null
                          ? `Executed pinned snapshot v${execution.version} (schema v${execution.schema_version}). Later draft edits or new publishes do not change it.`
                          : 'Executed a draft graph frozen at trigger time. Later draft edits do not change it.'}
                      </div>

                      {execution.error && (
                        <div className="alert alert-error"><Icon name="alert" size={15} /><span>{execution.error}</span></div>
                      )}

                      <div>
                        <div className="node-exec-label">Output</div>
                        <pre className="code-block">{JSON.stringify(execution.output ?? {}, null, 2)}</pre>
                      </div>

                      <div className="divider" />

                      <div className="row-between">
                        <div className="card-title">Node executions</div>
                        <span className="badge info">{execution.node_executions?.length ?? 0} nodes</span>
                      </div>

                      {(execution.node_executions?.length ?? 0) === 0 && <div className="muted small">No node executions recorded.</div>}

                      {execution.node_executions?.map((nodeExec) => (
                        <div key={nodeExec.id} className="node-exec">
                          <div className="node-exec-head">
                            <div>
                              <strong>{nodeExec.node_name}</strong>{' '}
                              <span>{nodeExec.node_type}</span>
                            </div>
                            <StatusBadge status={nodeExec.status} />
                          </div>
                          <div className="node-exec-body">
                            {nodeExec.error && (
                              <div className="alert alert-error"><Icon name="alert" size={14} /><span>{nodeExec.error}</span></div>
                            )}
                            <div className="node-exec-label">Output</div>
                            <pre className="code-block" style={{ maxHeight: 180 }}>{JSON.stringify(nodeExec.output_data ?? {}, null, 2)}</pre>
                          </div>
                        </div>
                      ))}
                    </>
                  )}
                </div>
              </div>
            </div>
          )}

          {tab === 'snapshots' && (
            <div className="stack">
              <div className="section-head">
                <div>
                  <div className="section-title">Versions (Snapshots)</div>
                  <div className="section-sub">
                    Immutable version history. Snapshots save a checkpoint version; <strong>Publish</strong> also marks the new version as the active published version. Restoring only updates the draft.
                  </div>
                </div>
                <div className="row" style={{ gap: 8 }}>
                  <button className="btn btn-sm" onClick={() => createSnap.mutate()} disabled={createSnap.isPending || !graph.data || dirty} title={dirty ? 'Save the graph before creating a snapshot' : 'Save a version checkpoint without publishing'}>
                    <Icon name="camera" size={14} /> {createSnap.isPending ? 'Creating…' : 'Save checkpoint'}
                  </button>
                  <button
                    className="btn btn-primary btn-sm"
                    onClick={() => setPublishOpen(true)}
                    disabled={!graph.data || nodes.length === 0 || publishWorkflow.isPending}
                    title={nodes.length === 0 ? 'Add at least one node before publishing' : 'Publish draft as next version'}
                  >
                    <Icon name="layers" size={14} /> Publish v{nextVersionNumber}
                  </button>
                </div>
              </div>

              <div className="card">
                <div className="card-body">
                  {snaps.isLoading && <div className="loading-inline"><span className="spinner" /> Loading snapshots…</div>}
                  {!snaps.isLoading && (snaps.data?.length ?? 0) === 0 && (
                    <div className="empty">
                      <span className="empty-icon"><Icon name="camera" size={22} /></span>
                      <div className="empty-title">No versions yet</div>
                      <div className="empty-text">Publish to create the first published version, or save a checkpoint before risky changes.</div>
                      <button className="btn btn-primary" onClick={() => setPublishOpen(true)} disabled={nodes.length === 0}>Publish v1</button>
                    </div>
                  )}
                  {!snaps.isLoading && (snaps.data?.length ?? 0) > 0 && (
                    <div className="snapshot-list">
                      {snaps.data!.map((snapshot) => {
                        const isPublishedVersion = snapshot.id === wf.data?.active_snapshot_id;
                        return (
                        <div key={snapshot.id} className="snapshot-item">
                          <span className="snapshot-version">v{snapshot.version}</span>
                          <div className="snapshot-copy">
                            <strong>{snapshot.name || 'Snapshot'}</strong>
                            <span>{snapshot.description || 'Graph capture'}</span>
                            <div className="snapshot-meta">
                              <span>{(snapshot.graph?.nodes || []).length} nodes</span>
                              <span>{(snapshot.graph?.edges || []).length} edges</span>
                              <span>{formatDateTime(snapshot.created_at)}</span>
                            </div>
                          </div>
                          <div className="row" style={{ gap: 6, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
                            {isPublishedVersion && <span className="badge success" title="Active published version">Published</span>}
                            <button
                              className="btn btn-sm"
                              onClick={() => runWorkflow.mutate({ snapshotId: snapshot.id })}
                              disabled={runWorkflow.isPending || !isActive}
                              title={!isActive ? 'Workflow is inactive' : `Run immutable version v${snapshot.version}`}
                            >
                              <Icon name="play" size={12} /> Run
                            </button>
                            <button className="btn btn-sm" onClick={() => setPreview(snapshot)}>Preview</button>
                            <button className="btn btn-sm btn-soft" onClick={() => setRestoreTarget(snapshot)} disabled={restoreSnap.isPending} title="Copy into draft (does not publish)">
                              <Icon name="history" size={13} /> Restore
                            </button>
                          </div>
                        </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      <Drawer
        open={!!preview}
        onClose={() => setPreview(null)}
        title={preview ? `Snapshot v${preview.version}` : 'Snapshot'}
        eyebrow="Version preview"
        description={preview?.description || 'Read-only view of the captured graph.'}
        actions={
          preview ? (
            <div className="row" style={{ gap: 6 }}>
              <button
                className="btn btn-sm btn-dark"
                onClick={() => runWorkflow.mutate({ snapshotId: preview.id })}
                disabled={runWorkflow.isPending || !isActive}
                title={!isActive ? 'Workflow is inactive' : `Run immutable v${preview.version}`}
              >
                <Icon name="play" size={13} /> Run v{preview.version}
              </button>
              <button className="btn btn-sm btn-primary" onClick={() => setRestoreTarget(preview)} disabled={restoreSnap.isPending}>
                <Icon name="history" size={13} /> {restoreSnap.isPending ? 'Restoring…' : 'Restore to draft'}
              </button>
            </div>
          ) : null
        }
      >
        {preview && (
          <>
            <div className="run-meta-grid">
              <div className="run-meta-box"><span>Nodes</span><strong>{(preview.graph?.nodes || []).length}</strong></div>
              <div className="run-meta-box"><span>Edges</span><strong>{(preview.graph?.edges || []).length}</strong></div>
              <div className="run-meta-box"><span>Captured</span><strong>{formatDateTime(preview.created_at)}</strong></div>
            </div>
            {preview.id === wf.data?.active_snapshot_id && (
              <div className="alert alert-success">
                <Icon name="check" size={15} />
                <span>This is the currently published version (<strong>v{preview.version}</strong>).</span>
              </div>
            )}
            <div className="alert alert-info">
              <Icon name="lock" size={15} />
              <span>This version is immutable. Restoring copies it into your draft graph in one transaction — it does not change the published version or alter the snapshot.</span>
            </div>
            <div>
              <div className="node-exec-label">Graph JSON</div>
              <pre className="code-block" style={{ maxHeight: 520 }}>{JSON.stringify(preview.graph, null, 2)}</pre>
            </div>
          </>
        )}
      </Drawer>

      <Modal
        open={publishOpen}
        onClose={() => setPublishOpen(false)}
        title={`Publish version v${nextVersionNumber}`}
        eyebrow="Draft → Published"
        description="Freeze the draft as the next immutable version and mark it as the active published version."
        size="sm"
        footer={
          <>
            <button className="btn btn-ghost" onClick={() => setPublishOpen(false)}>Cancel</button>
            <button
              className="btn btn-primary"
              onClick={() => publishWorkflow.mutate()}
              disabled={publishWorkflow.isPending || nodes.length === 0}
            >
              {publishWorkflow.isPending ? <><span className="spin" /> Publishing…</> : <><Icon name="layers" size={15} /> Publish v{nextVersionNumber}</>}
            </button>
          </>
        }
      >
        <div className="stack" style={{ gap: 10 }}>
          {dirty && (
            <div className="alert alert-info">
              <Icon name="save" size={15} />
              <span>You have unsaved canvas changes. They will be saved to the draft first and included in <strong>v{nextVersionNumber}</strong>.</span>
            </div>
          )}
          <div className="alert alert-info">
            <Icon name="lock" size={15} />
            <span>
              <strong>v{nextVersionNumber}</strong> becomes the active published version. <strong>Run published</strong> executes this exact frozen graph, even while you keep editing the draft.
            </span>
          </div>
          {activeSnapshot && (
            <div className="muted small">
              Previously published v{activeSnapshot.version} stays unchanged in Snapshots — existing runs pinned to v{activeSnapshot.version} still finish on v{activeSnapshot.version}.
            </div>
          )}
        </div>
      </Modal>

      <Modal
        open={!!restoreTarget}
        onClose={() => setRestoreTarget(null)}
        title={restoreTarget ? `Restore snapshot v${restoreTarget.version}` : 'Restore snapshot'}
        eyebrow="Version control"
        description="Restoring replaces the draft graph in a single transaction. The published version does not change until you publish."
        size="sm"
        footer={
          <>
            <button className="btn btn-ghost" onClick={() => setRestoreTarget(null)}>Cancel</button>
            <button
              className="btn btn-primary"
              onClick={() => restoreTarget && restoreSnap.mutate(restoreTarget.id)}
              disabled={restoreSnap.isPending}
            >
              {restoreSnap.isPending ? <><span className="spin" /> Restoring…</> : <><Icon name="history" size={15} /> Restore version</>}
            </button>
          </>
        }
      >
        {restoreTarget && (
          <>
            <div className="alert alert-error">
              <Icon name="alert" size={15} />
              <span>Any unsaved canvas changes will be discarded. The current graph is replaced by <strong>v{restoreTarget.version}</strong>.</span>
            </div>
            <div className="run-meta-grid">
              <div className="run-meta-box"><span>Nodes</span><strong>{(restoreTarget.graph?.nodes || []).length}</strong></div>
              <div className="run-meta-box"><span>Edges</span><strong>{(restoreTarget.graph?.edges || []).length}</strong></div>
              <div className="run-meta-box"><span>Captured</span><strong>{formatDateTime(restoreTarget.created_at)}</strong></div>
            </div>
          </>
        )}
      </Modal>

      <Modal
        open={detailsOpen}
        onClose={() => setDetailsOpen(false)}
        title="Workflow details"
        eyebrow="Settings"
        description="Rename the workflow or update its description. Graph changes are saved separately."
        size="sm"
        footer={
          <>
            <button className="btn btn-ghost" onClick={() => setDetailsOpen(false)}>Cancel</button>
            <button className="btn btn-primary" form="wf-details-form" type="submit" disabled={saveMeta.isPending || !name.trim()}>
              {saveMeta.isPending ? <><span className="spin" /> Saving…</> : <><Icon name="save" size={15} /> Save details</>}
            </button>
          </>
        }
      >
        <form
          id="wf-details-form"
          onSubmit={(event) => {
            event.preventDefault();
            if (name.trim()) saveMeta.mutate();
          }}
        >
          <div className="field">
            <label htmlFor="wf-details-name">Name</label>
            <input
              id="wf-details-name"
              className="input"
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Workflow name"
              autoFocus
            />
          </div>
          <div className="field">
            <label htmlFor="wf-details-description">Description</label>
            <textarea
              id="wf-details-description"
              className="input"
              rows={3}
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder="What this workflow does"
            />
          </div>
        </form>
      </Modal>

      <Modal
        open={deleteOpen}
        onClose={() => { setDeleteOpen(false); setDeleteConfirm(''); }}
        title="Delete workflow"
        eyebrow="Danger zone"
        description="This removes the workflow, its graph, snapshots, and execution history."
        tone="danger"
        size="sm"
        footer={
          <>
            <button className="btn btn-ghost" onClick={() => { setDeleteOpen(false); setDeleteConfirm(''); }}>Cancel</button>
            <button
              className="btn btn-danger"
              onClick={() => removeWorkflow.mutate()}
              disabled={deleteConfirm !== (wf.data?.name || name) || removeWorkflow.isPending}
            >
              {removeWorkflow.isPending ? <><span className="spin" /> Deleting…</> : <><Icon name="trash" size={15} /> Delete workflow</>}
            </button>
          </>
        }
      >
        <div className="alert alert-error">
          <Icon name="alert" size={15} />
          <span><strong>{wf.data?.name || name}</strong> and all of its run history will be permanently deleted. Type the workflow name to confirm.</span>
        </div>
        <div className="field">
          <label htmlFor="wf-delete-confirm">Workflow name</label>
          <input
            id="wf-delete-confirm"
            className="input"
            value={deleteConfirm}
            onChange={(event) => setDeleteConfirm(event.target.value)}
            placeholder={wf.data?.name || name}
          />
        </div>
      </Modal>
    </div>
  );
}
