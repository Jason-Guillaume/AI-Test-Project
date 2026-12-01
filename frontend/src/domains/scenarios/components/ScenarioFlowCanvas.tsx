/**
 * 业务场景 React Flow 可视化流程编排画布：
 * 支持节点新增/删除、连线、环路依赖校验、参数映射/条件分支属性编辑与执行状态标注。
 */
import { DeleteOutlined, PlusOutlined } from '@ant-design/icons';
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
import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ScenarioNodeInspector,
  type ScenarioStepNodeData,
} from '@/domains/scenarios/components/ScenarioNodeInspector';

import type { ApiDefinitionOut } from '@/shared/api/types';

export type { ScenarioStepNodeData };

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

export function ScenarioFlowCanvas({
  initialSteps,
  apis,
  executionStatusMap,
  onStepsChange,
}: {
  initialSteps: Array<Record<string, unknown>>;
  apis: ApiDefinitionOut[];
  executionStatusMap?: Record<string, 'passed' | 'failed' | 'running'>;
  onStepsChange: (steps: Array<Record<string, unknown>>) => void;
}) {
  const [nodes, setNodes, onNodesChange] = useNodesState<Node<ScenarioStepNodeData>>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  useEffect(() => {
    const builtNodes: Node<ScenarioStepNodeData>[] = initialSteps.map((step, idx) => ({
      id: String(step.id ?? `step-${idx + 1}`),
      position: { x: 80 + idx * 210, y: 110 + (idx % 2) * 50 },
      data: {
        label: String(step.name ?? step.label ?? `步骤 ${idx + 1}`),
        nodeType: String(step.type ?? 'api'),
        definition: step,
        status: executionStatusMap?.[String(step.id ?? `step-${idx + 1}`)] ?? 'idle',
      },
      style: { borderColor: 'var(--atp-borderStrong)', color: 'var(--atp-text)', background: 'var(--atp-surface)' },
    }));
    const builtEdges: Edge[] = builtNodes.flatMap((node) => {
      const raw = node.data.definition.depends_on;
      const sources = Array.isArray(raw) ? raw.map(String) : typeof raw === 'string' ? [raw] : [];
      return sources.map((source) => ({ id: `${source}-${node.id}`, source, target: node.id }));
    });
    setNodes(builtNodes);
    setEdges(builtEdges);
    setSelectedId(builtNodes[0]?.id ?? null);
    onStepsChange(initialSteps);
  }, [initialSteps, executionStatusMap, onStepsChange, setNodes, setEdges]);

  const cycleDetected = useMemo(() => hasCycle(nodes, edges), [nodes, edges]);

  const emitSteps = useCallback(
    (nextNodes: Node<ScenarioStepNodeData>[], nextEdges: Edge[]) => {
      onStepsChange(
        nextNodes.map((n) => ({
          ...n.data.definition,
          id: n.id,
          name: n.data.label,
          type: n.data.nodeType,
          depends_on: nextEdges.filter((e) => e.target === n.id).map((e) => e.source),
        })),
      );
    },
    [onStepsChange],
  );

  const handleConnect = useCallback(
    (params: Connection) => {
      const next = addEdge({ ...params, animated: true }, edges);
      setEdges(next);
      emitSteps(nodes, next);
    },
    [edges, nodes, emitSteps, setEdges],
  );

  const handleAddNode = (nodeType: ScenarioStepNodeData['nodeType']) => {
    const nextId = `step-${crypto.randomUUID()}`;
    const newNode: Node<ScenarioStepNodeData> = {
      id: nextId,
      position: { x: 100 + nodes.length * 160, y: 120 + (nodes.length % 2) * 60 },
      data: {
        label: nodeType === 'assert' ? '变量断言' : '接口调用',
        nodeType,
        definition: {},
      },
      style: { border: '1px solid var(--atp-brand)', borderRadius: 6, padding: 8, background: 'var(--atp-surface)', minWidth: 150 },
    };
    const nextNodes = [...nodes, newNode];
    setNodes(nextNodes);
    setSelectedId(nextId);
    emitSteps(nextNodes, edges);
  };

  const handleDeleteSelected = () => {
    if (!selectedId) return;
    const nextNodes = nodes.filter((n) => n.id !== selectedId);
    const nextEdges = edges.filter((e) => e.source !== selectedId && e.target !== selectedId);
    setNodes(nextNodes);
    setEdges(nextEdges);
    setSelectedId(nextNodes[0]?.id ?? null);
    emitSteps(nextNodes, nextEdges);
  };

  const selectedNode = nodes.find((n) => n.id === selectedId) ?? null;

  const updateSelectedNode = (patch: Partial<ScenarioStepNodeData>) => {
    if (!selectedId) return;
    const nextNodes = nodes.map((n) => (n.id === selectedId ? { ...n, data: { ...n.data, ...patch } } : n));
    setNodes(nextNodes);
    emitSteps(nextNodes, edges);
  };

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={10}>
      <Space wrap style={{ justifyContent: 'space-between', width: '100%' }}>
        <Space wrap>
          <Button size="small" icon={<PlusOutlined />} onClick={() => handleAddNode('api')}>
            接口节点
          </Button>
          <Button size="small" icon={<PlusOutlined />} onClick={() => handleAddNode('assert')}>
            变量断言
          </Button>
          <Button size="small" danger icon={<DeleteOutlined />} disabled={!selectedId} onClick={handleDeleteSelected}>
            删除选中节点
          </Button>
        </Space>
        <Tag color={cycleDetected ? 'error' : 'success'}>
          {cycleDetected ? '依赖检查失败：存在环路' : `依赖检查通过 · ${nodes.length} 节点 / ${edges.length} 连线`}
        </Tag>
      </Space>

      {cycleDetected ? (
        <Alert type="error" showIcon message="流程图中存在循环依赖，请移除环形连线后再保存或执行。" />
      ) : null}

      <div className="atp-split-pane" style={{ gridTemplateColumns: '1fr 260px' }}>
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

        <ScenarioNodeInspector
          nodeData={selectedNode?.data ?? null}
          apis={apis}
          onChange={updateSelectedNode}
        />
      </div>
    </Space>
  );
}
