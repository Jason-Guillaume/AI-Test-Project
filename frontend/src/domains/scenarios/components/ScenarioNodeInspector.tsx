/**
 * 业务场景节点属性检查器：编辑选中节点的名称、类型、参数映射与条件分支表达式。
 */
import { Form, Input, Select } from 'antd';

export interface ScenarioStepNodeData extends Record<string, unknown> {
  label: string;
  nodeType: 'api' | 'condition' | 'extract' | 'wait';
  paramMapping: string;
  conditionExpr: string;
  status?: 'idle' | 'running' | 'passed' | 'failed';
}

interface ScenarioNodeInspectorProps {
  nodeData: ScenarioStepNodeData | null;
  onChange: (patch: Partial<ScenarioStepNodeData>) => void;
}

export function ScenarioNodeInspector({ nodeData, onChange }: ScenarioNodeInspectorProps) {
  return (
    <div style={{ border: '1px solid #e2e8f0', borderRadius: 6, padding: 12, background: '#fff' }}>
      <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 10 }}>节点属性配置</div>
      {nodeData ? (
        <Form layout="vertical" size="small">
          <Form.Item label="节点名称">
            <Input
              value={nodeData.label}
              onChange={(e) => onChange({ label: e.target.value })}
            />
          </Form.Item>
          <Form.Item label="节点类型">
            <Select
              value={nodeData.nodeType}
              onChange={(val) => onChange({ nodeType: val })}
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
              value={nodeData.paramMapping}
              onChange={(e) => onChange({ paramMapping: e.target.value })}
            />
          </Form.Item>
          <Form.Item label="条件分支表达式">
            <Input
              placeholder="如：$.status == 'PAID'"
              value={nodeData.conditionExpr}
              onChange={(e) => onChange({ conditionExpr: e.target.value })}
            />
          </Form.Item>
        </Form>
      ) : (
        <div style={{ color: '#64748b', fontSize: 12 }}>点击画布中的节点以编辑参数映射与条件表达式</div>
      )}
    </div>
  );
}
