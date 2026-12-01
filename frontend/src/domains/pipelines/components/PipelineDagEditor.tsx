/**
 * 本地流水线 DAG 可视化编排与 YAML 双向配置组件（基于 React Flow + Monaco Editor）。
 */
import { PlusOutlined } from '@ant-design/icons';
import {
  Background,
  Controls,
  ReactFlow,
  addEdge,
  useEdgesState,
  useNodesState,
  type Connection,
  type Edge,
  type Node,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Button, Space, Tabs, Tag } from 'antd';
import { useCallback, useState } from 'react';
import { CodeEditor } from '@/shared/components/CodeEditor';

const DEFAULT_YAML = `version: "2.0"
workspace: local
stages:
  - id: checkout
    name: 拉取本地工作区代码
    command: git status
  - id: pytest
    name: 运行 API 自动化测试
    depends_on: [checkout]
    command: pytest --alluredir=allure-results
  - id: allure
    name: 生成 Allure 在线报告
    depends_on: [pytest]
    command: allure generate allure-results -o allure-report
`;

const INITIAL_NODES: Node[] = [
  { id: 'checkout', position: { x: 60, y: 110 }, data: { label: '1. 工作区代码检出' }, style: { borderRadius: 6, border: '1px solid #1d4ed8', padding: 8, background: '#fff' } },
  { id: 'pytest', position: { x: 290, y: 110 }, data: { label: '2. Pytest 自动化执行' }, style: { borderRadius: 6, border: '1px solid #cbd5e1', padding: 8, background: '#fff' } },
  { id: 'allure', position: { x: 540, y: 110 }, data: { label: '3. Allure 报告归档' }, style: { borderRadius: 6, border: '1px solid #16a34a', padding: 8, background: '#fff' } },
];

const INITIAL_EDGES: Edge[] = [
  { id: 'e-1-2', source: 'checkout', target: 'pytest', animated: true },
  { id: 'e-2-3', source: 'pytest', target: 'allure', animated: true },
];

export function PipelineDagEditor({
  yamlValue,
  onYamlChange,
}: {
  yamlValue?: string;
  onYamlChange?: (next: string) => void;
}) {
  const [nodes, setNodes, onNodesChange] = useNodesState(INITIAL_NODES);
  const [edges, setEdges, onEdgesChange] = useEdgesState(INITIAL_EDGES);
  const [yamlText, setYamlText] = useState(yamlValue || DEFAULT_YAML);

  const handleConnect = useCallback(
    (params: Connection) => setEdges((eds) => addEdge({ ...params, animated: true }, eds)),
    [setEdges],
  );

  const handleAddStage = () => {
    const id = `stage-${nodes.length + 1}`;
    setNodes((nds) => [
      ...nds,
      {
        id,
        position: { x: 100 + nds.length * 180, y: 200 },
        data: { label: `${nds.length + 1}. 新增执行阶段` },
        style: { borderRadius: 6, border: '1px solid #1d4ed8', padding: 8, background: '#fff' },
      },
    ]);
  };

  return (
    <Tabs
      size="small"
      items={[
        {
          key: 'dag',
          label: 'DAG 可视化编排',
          children: (
            <Space direction="vertical" style={{ width: '100%' }} size={8}>
              <Space style={{ justifyContent: 'space-between', width: '100%' }}>
                <Button size="small" icon={<PlusOutlined />} onClick={handleAddStage}>
                  添加阶段节点
                </Button>
                <Tag color="blue">
                  {nodes.length} 个阶段 · {edges.length} 条依赖边
                </Tag>
              </Space>
              <div style={{ height: 320, border: '1px solid #e2e8f0', borderRadius: 6, background: '#f8fafc' }}>
                <ReactFlow
                  nodes={nodes}
                  edges={edges}
                  onNodesChange={onNodesChange}
                  onEdgesChange={onEdgesChange}
                  onConnect={handleConnect}
                  fitView
                >
                  <Background gap={16} color="#e2e8f0" />
                  <Controls />
                </ReactFlow>
              </div>
            </Space>
          ),
        },
        {
          key: 'yaml',
          label: 'YAML 流水线配置',
          children: (
            <CodeEditor
              title="pipeline.yaml"
              language="yaml"
              height={330}
              value={yamlText}
              onChange={(next) => {
                setYamlText(next);
                onYamlChange?.(next);
              }}
            />
          ),
        },
      ]}
    />
  );
}
