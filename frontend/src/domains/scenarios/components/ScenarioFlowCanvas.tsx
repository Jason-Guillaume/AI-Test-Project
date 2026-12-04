/**
 * 业务场景 React Flow 可视化流程编排画布：
 * 支持节点新增/删除、连线、撤销/重做、环路依赖校验、远程接口选择与执行状态高亮。
 */
import { DeleteOutlined, PlusOutlined, RedoOutlined, UndoOutlined } from '@ant-design/icons';
import {
  Background,
  Controls,
  MiniMap,
  ReactFlow,
  addEdge,
  useEdgesState,
  useNodesState,
  type Connection,
  type Edge,
  type Node,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Alert, Button, Space, Tag } from 'antd';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ScenarioNodeInspector,
  type ScenarioStepNodeData,
} from '@/domains/scenarios/components/ScenarioNodeInspector';

export type { ScenarioStepNodeData };

interface Snapshot {
  nodes: Node<ScenarioStepNodeData>[];
  edges: Edge[];
}

function hasCycle(nodes: Node[], edges: Edge[]): boolean {
  const adj = new Map<string, string[]>();
  nodes.forEach((n) => adj.set(n.id, []));
  edges.forEach((e) => adj.get(e.source)?.push(e.target));
  const state = new Map<string, number>();
  const dfs = (u: string): boolean => {
    state.set(u, 1);
    for (const v of adj.get(u) ?? []) {
      if (state.get(v) === 1) return true;
      if (!state.get(v) && dfs(v)) return true;
    }
    state.set(u, 2);
    return false;
  };
  return nodes.some((n) => !state.get(n.id) && dfs(n.id));
}

function borderForStatus(status?: string): string {
  if (status === 'passed') return '#52c41a';
  if (status === 'failed') return '#ff4d4f';
  if (status === 'running') return '#1677ff';
  return 'var(--atp-borderStrong)';
}

export function ScenarioFlowCanvas({
  projectId,
  initialSteps,
  executionStatusMap,
  onStepsChange,
  onDirtyChange,
}: {
  projectId: number;
  initialSteps: Array<Record<string, unknown>>;
  executionStatusMap?: Record<string, 'passed' | 'failed' | 'running'>;
  onStepsChange: (steps: Array<Record<string, unknown>>) => void;
  onDirtyChange?: (dirty: boolean) => void;
}) {
  const [nodes, setNodes, onNodesChange] = useNodesState<Node<ScenarioStepNodeData>>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [undoStack, setUndoStack] = useState<Snapshot[]>([]);
  const [redoStack, setRedoStack] = useState<Snapshot[]>([]);
  const initializedRef = useRef(false);

  useEffect(() => {
    const builtNodes: Node<ScenarioStepNodeData>[] = initialSteps.map((step, idx) => {
      const id = String(step.id ?? `step-${idx + 1}`);
      const status = executionStatusMap?.[id] ?? 'idle';
      return {
        id,
        position: { x: 80 + idx * 210, y: 110 + (idx % 2) * 50 },
        data: {
          label: String(step.name ?? step.label ?? `步骤 ${idx + 1}`),
          nodeType: String(step.type ?? 'api'),
          definition: step,
          status,
        },
        style: { border: `1.5px solid ${borderForStatus(status)}`, borderRadius: 6, color: 'var(--atp-text)', background: 'var(--atp-surface)' },
      };
    });
    const builtEdges: Edge[] = builtNodes.flatMap((node) => {
      const raw = node.data.definition.depends_on;
      const sources = Array.isArray(raw) ? raw.map(String) : typeof raw === 'string' ? [raw] : [];
      return sources.map((source) => ({ id: `${source}-${node.id}`, source, target: node.id }));
    });
    setNodes(builtNodes);
    setEdges(builtEdges);
    setSelectedId(builtNodes[0]?.id ?? null);
    setUndoStack([]);
    setRedoStack([]);
    initializedRef.current = true;
    onStepsChange(initialSteps);
    onDirtyChange?.(false);
  }, [initialSteps, executionStatusMap, onStepsChange, onDirtyChange, setNodes, setEdges]);

  const cycleDetected = useMemo(() => hasCycle(nodes, edges), [nodes, edges]);

  const emitSteps = useCallback(
    (nextNodes: Node<ScenarioStepNodeData>[], nextEdges: Edge[], markDirty = true) => {
      onStepsChange(
        nextNodes.map((n) => ({
          ...n.data.definition,
          id: n.id,
          name: n.data.label,
          type: n.data.nodeType,
          depends_on: nextEdges.filter((e) => e.target === n.id).map((e) => e.source),
        })),
      );
      if (markDirty && initializedRef.current) onDirtyChange?.(true);
    },
    [onStepsChange, onDirtyChange],
  );

  const commitChange = useCallback(
    (nextNodes: Node<ScenarioStepNodeData>[], nextEdges: Edge[]) => {
      setUndoStack((prev) => [...prev.slice(-29), { nodes, edges }]);
      setRedoStack([]);
      setNodes(nextNodes);
      setEdges(nextEdges);
      emitSteps(nextNodes, nextEdges, true);
    },
    [nodes, edges, setNodes, setEdges, emitSteps],
  );

  const handleUndo = () => {
    const prev = undoStack[undoStack.length - 1];
    if (!prev) return;
    setUndoStack((s) => s.slice(0, -1));
    setRedoStack((s) => [...s, { nodes, edges }]);
    setNodes(prev.nodes);
    setEdges(prev.edges);
    emitSteps(prev.nodes, prev.edges, true);
  };

  const handleRedo = () => {
    const next = redoStack[redoStack.length - 1];
    if (!next) return;
    setRedoStack((s) => s.slice(0, -1));
    setUndoStack((s) => [...s, { nodes, edges }]);
    setNodes(next.nodes);
    setEdges(next.edges);
    emitSteps(next.nodes, next.edges, true);
  };

  const handleConnect = useCallback(
    (params: Connection) => {
      commitChange(nodes, addEdge({ ...params, animated: true }, edges));
    },
    [edges, nodes, commitChange],
  );

  const handleAddNode = (nodeType: ScenarioStepNodeData['nodeType']) => {
    const nextId = `step-${crypto.randomUUID().slice(0, 8)}`;
    const newNode: Node<ScenarioStepNodeData> = {
      id: nextId,
      position: { x: 100 + nodes.length * 160, y: 120 + (nodes.length % 2) * 60 },
      data: { label: nodeType === 'assert' ? '变量断言' : '接口调用', nodeType, definition: {} },
      style: { border: '1px solid var(--atp-brand)', borderRadius: 6, padding: 8, background: 'var(--atp-surface)', minWidth: 150 },
    };
    commitChange([...nodes, newNode], edges);
    setSelectedId(nextId);
  };

  const handleDeleteSelected = () => {
    if (!selectedId) return;
    const nextNodes = nodes.filter((n) => n.id !== selectedId);
    const nextEdges = edges.filter((e) => e.source !== selectedId && e.target !== selectedId);
    commitChange(nextNodes, nextEdges);
    setSelectedId(nextNodes[0]?.id ?? null);
  };

  const selectedNode = nodes.find((n) => n.id === selectedId) ?? null;

  const updateSelectedNode = (patch: Partial<ScenarioStepNodeData>) => {
    if (!selectedId) return;
    const nextNodes = nodes.map((n) => (n.id === selectedId ? { ...n, data: { ...n.data, ...patch } } : n));
    commitChange(nextNodes, edges);
  };

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={10}>
      <Space wrap style={{ justifyContent: 'space-between', width: '100%' }}>
        <Space wrap>
          <Button size="small" icon={<PlusOutlined />} onClick={() => handleAddNode('api')}>接口节点</Button>
          <Button size="small" icon={<PlusOutlined />} onClick={() => handleAddNode('assert')}>变量断言</Button>
          <Button size="small" icon={<UndoOutlined />} disabled={undoStack.length === 0} onClick={handleUndo}>撤销</Button>
          <Button size="small" icon={<RedoOutlined />} disabled={redoStack.length === 0} onClick={handleRedo}>重做</Button>
          <Button size="small" danger icon={<DeleteOutlined />} disabled={!selectedId} onClick={handleDeleteSelected}>删除选中节点</Button>
        </Space>
        <Tag color={cycleDetected ? 'error' : 'success'}>
          {cycleDetected ? '依赖检查失败：存在环路' : `依赖检查通过 · ${nodes.length} 节点 / ${edges.length} 连线`}
        </Tag>
      </Space>

      {cycleDetected && <Alert type="error" showIcon message="流程图中存在循环依赖，请移除环形连线后再保存或执行。" />}

      <div className="atp-split-pane" style={{ gridTemplateColumns: '1fr 270px' }}>
        <div style={{ height: 380, border: '1px solid var(--atp-border)', borderRadius: 6, background: 'var(--atp-subtle)' }}>
          <ReactFlow
            nodes={nodes}
            edges={edges}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            onConnect={handleConnect}
            onNodeClick={(_, node) => setSelectedId(node.id)}
            deleteKeyCode={null}
            fitView
          >
            <Background gap={16} color="var(--atp-border)" />
            <Controls />
            <MiniMap pannable zoomable />
          </ReactFlow>
        </div>

        <ScenarioNodeInspector projectId={projectId} nodeData={selectedNode?.data ?? null} onChange={updateSelectedNode} />
      </div>
    </Space>
  );
}
