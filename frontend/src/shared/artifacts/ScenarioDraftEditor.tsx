/**
 * 业务场景结构化编辑器（复用 React Flow 画布预览 + 步骤依赖校验，替代原始 JSON 文本框）。
 */
import { DeleteOutlined, PlusOutlined } from '@ant-design/icons';
import { Background, Controls, ReactFlow, type Edge, type Node } from '@xyflow/react';
import { Alert, Button, Input, Select, Space, Tag, Typography } from 'antd';
import { useMemo } from 'react';

export interface ScenarioStep {
  id?: string;
  name?: string;
  action?: string;
  api_path?: string;
  depends_on?: string[];
  extract?: string;
  [key: string]: unknown;
}

interface ScenarioDraftEditorProps {
  name: string;
  steps: ScenarioStep[];
  disabled?: boolean;
  onChangeName: (name: string) => void;
  onChangeSteps: (steps: ScenarioStep[]) => void;
}

function detectCycle(steps: ScenarioStep[]): boolean {
  const keys = steps.map((s, i) => String(s.id || `step_${i + 1}`));
  const deps = new Map<string, string[]>();
  steps.forEach((s, i) => deps.set(keys[i], Array.isArray(s.depends_on) ? s.depends_on.map(String) : []));
  const visited = new Set<string>();
  const stack = new Set<string>();
  const dfs = (k: string): boolean => {
    if (stack.has(k)) return true;
    if (visited.has(k)) return false;
    visited.add(k);
    stack.add(k);
    for (const d of deps.get(k) ?? []) {
      if (deps.has(d) && dfs(d)) return true;
    }
    stack.delete(k);
    return false;
  };
  return keys.some(dfs);
}

export function ScenarioDraftEditor({
  name, steps, disabled = false, onChangeName, onChangeSteps,
}: ScenarioDraftEditorProps) {
  const stepKeys = useMemo(() => steps.map((s, i) => String(s.id || `step_${i + 1}`)), [steps]);
  const hasCycle = useMemo(() => detectCycle(steps), [steps]);

  const { nodes, edges } = useMemo<{ nodes: Node[]; edges: Edge[] }>(() => {
    const flowNodes: Node[] = steps.map((step, idx) => ({
      id: stepKeys[idx],
      position: { x: 24 + (idx % 3) * 210, y: 20 + Math.floor(idx / 3) * 96 },
      data: { label: `${idx + 1}. ${step.name || step.action || stepKeys[idx]}` },
    }));
    const flowEdges: Edge[] = [];
    steps.forEach((step, idx) => {
      const target = stepKeys[idx];
      const deps = Array.isArray(step.depends_on) ? step.depends_on.map(String) : [];
      if (deps.length > 0) {
        deps.forEach((src) => {
          if (stepKeys.includes(src) && src !== target) {
            flowEdges.push({ id: `${src}->${target}`, source: src, target, animated: true });
          }
        });
      } else if (idx > 0) {
        flowEdges.push({ id: `${stepKeys[idx - 1]}->${target}`, source: stepKeys[idx - 1], target });
      }
    });
    return { nodes: flowNodes, edges: flowEdges };
  }, [steps, stepKeys]);

  const updateStep = (idx: number, patch: Partial<ScenarioStep>) => {
    onChangeSteps(steps.map((s, i) => (i === idx ? { ...s, ...patch } : s)));
  };

  return (
    <Space direction="vertical" size={10} className="atp-full-width">
      <Space wrap style={{ width: '100%', justifyContent: 'space-between' }}>
        <Input
          size="small"
          aria-label="业务场景名称"
          disabled={disabled}
          style={{ width: 260 }}
          placeholder="输入业务场景名称"
          value={name}
          onChange={(e) => onChangeName(e.target.value)}
        />
        <Tag color={hasCycle ? 'error' : 'success'}>
          {hasCycle ? '依赖存在环路' : `拓扑有效 · ${steps.length} 个步骤`}
        </Tag>
      </Space>

      {hasCycle ? (
        <Alert type="error" showIcon message="场景步骤存在循环依赖，请修正前置依赖后再保存入库。" />
      ) : null}

      {nodes.length > 0 ? (
        <div className="atp-scenario-canvas" aria-label="业务场景步骤拓扑预览">
          <ReactFlow nodes={nodes} edges={edges} fitView nodesDraggable={false} nodesConnectable={false} elementsSelectable={false}>
            <Background gap={16} size={1} />
            <Controls showInteractive={false} />
          </ReactFlow>
        </div>
      ) : null}

      <Space direction="vertical" size={6} className="atp-full-width">
        {steps.map((step, idx) => {
          const curKey = stepKeys[idx];
          return (
            <div key={curKey} className="atp-scenario-step-row">
              <Typography.Text strong style={{ minWidth: 28 }}>#{idx + 1}</Typography.Text>
              <Input
                size="small" disabled={disabled} placeholder="步骤名称"
                value={String(step.name ?? '')} onChange={(e) => updateStep(idx, { name: e.target.value })}
              />
              <Input
                size="small" disabled={disabled} placeholder="接口路径或动作"
                value={String(step.api_path ?? step.action ?? '')}
                onChange={(e) => updateStep(idx, { api_path: e.target.value, action: e.target.value })}
              />
              <Select
                mode="multiple" size="small" disabled={disabled} style={{ minWidth: 130 }}
                placeholder="前置依赖"
                value={Array.isArray(step.depends_on) ? step.depends_on.map(String) : []}
                onChange={(depends_on) => updateStep(idx, { depends_on })}
                options={stepKeys.filter((k) => k !== curKey).map((k) => ({ value: k, label: k }))}
              />
              <Input
                size="small" disabled={disabled} placeholder="变量映射（如 order_id=$.id）"
                value={String(step.extract ?? '')} onChange={(e) => updateStep(idx, { extract: e.target.value })}
              />
              {!disabled ? (
                <Button
                  size="small" type="text" danger icon={<DeleteOutlined />} aria-label={`删除步骤 ${idx + 1}`}
                  onClick={() => onChangeSteps(steps.filter((_, i) => i !== idx))}
                />
              ) : null}
            </div>
          );
        })}
        {!disabled ? (
          <Button
            size="small" icon={<PlusOutlined />}
            onClick={() => onChangeSteps([...steps, { id: `step_${steps.length + 1}`, name: '', action: '', depends_on: [] }])}
          >
            新增场景步骤
          </Button>
        ) : null}
      </Space>
    </Space>
  );
}
