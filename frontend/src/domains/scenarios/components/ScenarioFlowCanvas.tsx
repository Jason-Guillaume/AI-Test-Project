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
import { Alert, Button, Form, Input, Select, Space, Tag } from 'antd';
import { useCallback, useEffect, useMemo, useState } from 'react';

export interface ScenarioStepNodeData extends Record<string, unknown> {
  label: string;
  nodeType: 'api' | 'condition' | 'extract' | 'wait';
  paramMapping: string;
  conditionExpr: string;
  status?: 'idle' | 'running' | 'passed' | 'failed';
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

export function ScenarioFlowCanvas({
  initialSteps,
  executionStatusMap,
  onStepsChange,
}: {
  initialSteps: Array<Record<string, unknown>>;
  executionStatusMap?: Record<string, 'passed' | 'failed' | 'running'>;
  onStepsChange: (steps: Array<Record<string, unknown>>) => void;
}) {
  const [nodes, setNodes, onNodesChange] = useNodesState<Node<ScenarioStepNodeData>>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  useEffect(() => {
    const builtNodes: Node<ScenarioStepNodeData>[] =
      initialSteps.length > 0
        ? initialSteps.map((step, idx) => ({
            id: String(step.id ?? `step-${idx + 1}`),
            position: { x: 80 + idx * 210, y: 110 + (idx % 2) * 50 },
            data: {
              label: String(step.name ?? step.label ?? `步骤 ${idx + 1}`),
              nodeType: (step.type as ScenarioStepNodeData['nodeType']) ?? 'api',
              paramMapping: String(step.param_mapping ?? ''),
              conditionExpr: String(step.condition ?? ''),
              status: executionStatusMap?.[String(step.id ?? `step-${idx + 1}`)] ?? 'idle',
            },
            style: {
              border: '1px solid #cbd5e1',
              borderRadius: 6,
              padding: 8,
              background: '#ffffff',
              minWidth: 150,
              fontSize: 12,
            },
          }))
        : [
            {
              id: 'step-1',
              position: { x: 80, y: 120 },
              data: { label: '登录获取 Token', nodeType: 'api', paramMapping: 'token <- $.data.token', conditionExpr: '' },
              style: { border: '1px solid #1d4ed8', borderRadius: 6, padding: 8, background: '#fff', minWidth: 150 },
            },
            {
              id: 'step-2',
              position: { x: 310, y: 120 },
              data: { label: '校验业务响应', nodeType: 'condition', paramMapping: '', conditionExpr: 'status == 200' },
              style: { border: '1px solid #cbd5e1', borderRadius: 6, padding: 8, background: '#fff', minWidth: 150 },
            },
          ];

    const builtEdges: Edge[] = [];
    for (let i = 0; i < builtNodes.length - 1; i++) {
      builtEdges.push({
        id: `e-${builtNodes[i].id}-${builtNodes[i + 1].id}`,
        source: builtNodes[i].id,
        target: builtNodes[i + 1].id,
        animated: true,
      });
    }
    setNodes(builtNodes);
    setEdges(builtEdges);
    setSelectedId(builtNodes[0]?.id ?? null);
  }, [initialSteps, executionStatusMap, setNodes, setEdges]);

  const cycleDetected = useMemo(() => hasCycle(nodes, edges), [nodes, edges]);

  const emitSteps = useCallback(
    (nextNodes: Node<ScenarioStepNodeData>[], nextEdges: Edge[]) => {
      onStepsChange(
        nextNodes.map((n) => ({
          id: n.id,
          name: n.data.label,
          type: n.data.nodeType,
          param_mapping: n.data.paramMapping,
          condition: n.data.conditionExpr,
          depends_on: nextEdges.filter((e) => e.target === n.id).map((e) => e.source),
        })),
      );
    },
    [onStepsChange],
  );

  const handleConnect = useCallback(
    (params: Connection) => {
      setEdges((eds) => {
        const next = addEdge({ ...params, animated: true }, eds);
        emitSteps(nodes, next);
        return next;
      });
    },
    [nodes, emitSteps, setEdges],
  );

  const handleAddNode = (nodeType: ScenarioStepNodeData['nodeType']) => {
    const nextId = `step-${Date.now().toString().slice(-4)}`;
    const newNode: Node<ScenarioStepNodeData> = {
      id: nextId,
      position: { x: 100 + nodes.length * 160, y: 120 + (nodes.length % 2) * 60 },
      data: {
        label: nodeType === 'condition' ? '条件分支' : nodeType === 'extract' ? '变量提取' : '接口调用节点',
        nodeType,
        paramMapping: '',
        conditionExpr: nodeType === 'condition' ? '$.code == 0' : '',
      },
      style: { border: '1px solid #1d4ed8', borderRadius: 6, padding: 8, background: '#fff', minWidth: 150 },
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
            + 接口节点
          </Button>
          <Button size="small" icon={<PlusOutlined />} onClick={() => handleAddNode('condition')}>
            + 条件分支
          </Button>
          <Button size="small" icon={<PlusOutlined />} onClick={() => handleAddNode('extract')}>
            + 变量提取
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
        <div style={{ height: 380, border: '1px solid #e2e8f0', borderRadius: 6, background: '#f8fafc' }}>
          <ReactFlow
            nodes={nodes}
            edges={edges}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            onConnect={handleConnect}
            onNodeClick={(_, node) => setSelectedId(node.id)}
            fitView
          >
            <Background gap={16} color="#e2e8f0" />
            <Controls />
            <MiniMap pannable zoomable />
          </ReactFlow>
        </div>

        <div style={{ border: '1px solid #e2e8f0', borderRadius: 6, padding: 12, background: '#fff' }}>
          <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 10 }}>节点属性配置</div>
          {selectedNode ? (
            <Form layout="vertical" size="small">
              <Form.Item label="节点名称">
                <Input
                  value={selectedNode.data.label}
                  onChange={(e) => updateSelectedNode({ label: e.target.value })}
                />
              </Form.Item>
              <Form.Item label="节点类型">
                <Select
                  value={selectedNode.data.nodeType}
                  onChange={(val) => updateSelectedNode({ nodeType: val })}
                  options={[
                    { value: 'api', label: '接口调用' },
                    { value: 'condition', label: '条件分支' },
                    { value: 'extract', label: '变量提取' },
                    { value: 'wait', label: '等待延迟' },
                  ]}
                />
              </Form.Item>
              <Form.Item label="参数映射">
                <Input.TextArea
                  rows={2}
                  placeholder="如：order_id <- $.data.id"
                  value={selectedNode.data.paramMapping}
                  onChange={(e) => updateSelectedNode({ paramMapping: e.target.value })}
                />
              </Form.Item>
              <Form.Item label="条件分支表达式">
                <Input
                  placeholder="如：$.status == 'PAID'"
                  value={selectedNode.data.conditionExpr}
                  onChange={(e) => updateSelectedNode({ conditionExpr: e.target.value })}
                />
              </Form.Item>
            </Form>
          ) : (
            <div style={{ color: '#64748b', fontSize: 12 }}>点击画布中的节点以编辑参数映射与条件表达式</div>
          )}
        </div>
      </div>
    </Space>
  );
}
