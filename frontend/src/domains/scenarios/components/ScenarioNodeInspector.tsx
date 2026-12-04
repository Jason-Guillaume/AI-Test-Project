/**
 * 业务场景节点配置面板：支持远程分页接口检索（突破首页 100 条限制）与条件/断言规则编辑。
 */
import { Form, Input, Select } from 'antd';
import { apiTestingApi } from '@/domains/api-testing/api/apiTestingApi';
import { RemoteResourceSelect } from '@/shared/components/RemoteResourceSelect';

interface Rule extends Record<string, unknown> {
  var?: string;
  operator?: string;
  expected?: unknown;
}

export interface ScenarioStepNodeData extends Record<string, unknown> {
  label: string;
  nodeType: string;
  definition: Record<string, unknown>;
  status?: 'idle' | 'running' | 'passed' | 'failed';
}

export function ScenarioNodeInspector({
  projectId,
  nodeData,
  onChange,
}: {
  projectId: number;
  nodeData: ScenarioStepNodeData | null;
  onChange: (patch: Partial<ScenarioStepNodeData>) => void;
}) {
  const definition = nodeData?.definition ?? {};
  const isAssertion = nodeData?.nodeType === 'assert';
  const ruleKey = isAssertion ? 'assertion' : 'condition';
  const currentRule = definition[ruleKey];
  const rule = (currentRule && typeof currentRule === 'object' ? currentRule : {}) as Rule;
  const patch = (update: Record<string, unknown>) => onChange({ definition: { ...definition, ...update } });
  const patchRule = (change: Rule) => patch({ [ruleKey]: { ...rule, ...change } });

  return (
    <section className="atp-surface atp-node-inspector">
      <strong>节点配置</strong>
      {nodeData ? (
        <Form layout="vertical" size="small">
          <Form.Item label="节点名称">
            <Input value={nodeData.label} onChange={(e) => onChange({ label: e.target.value })} />
          </Form.Item>
          <Form.Item label="节点类型">
            <Select
              value={nodeData.nodeType}
              onChange={(nodeType) => onChange({ nodeType })}
              options={[
                { value: 'api', label: '接口调用' },
                { value: 'assert', label: '变量断言' },
                ...(!['api', 'assert'].includes(nodeData.nodeType)
                  ? [{ value: nodeData.nodeType, label: `已有类型 · ${nodeData.nodeType}` }]
                  : []),
              ]}
            />
          </Form.Item>
          {nodeData.nodeType === 'api' && (
            <Form.Item label="项目接口（支持远程检索）">
              <RemoteResourceSelect
                aria-label="项目接口"
                placeholder="输入接口名称或路径搜索"
                queryKeyPrefix={['project', projectId, 'scenario-api-picker']}
                value={typeof definition.api_definition_id === 'number' ? definition.api_definition_id : undefined}
                fallbackOption={
                  typeof definition.api_definition_id === 'number'
                    ? {
                        value: definition.api_definition_id,
                        label: String(definition.api_label ?? `接口 #${definition.api_definition_id}`),
                      }
                    : null
                }
                fetchPage={async ({ page, page_size, keyword }) => {
                  const res = await apiTestingApi.listApis(projectId, { page, page_size, keyword });
                  return {
                    total: res.total,
                    items: res.items.map((api) => ({ value: api.id, label: `${api.method} · ${api.name} (${api.path})` })),
                  };
                }}
                onChange={(id, option) => {
                  const opt = Array.isArray(option) ? option[0] : option;
                  patch({ api_definition_id: Number(id), api_label: opt?.label });
                }}
              />
            </Form.Item>
          )}
          <Form.Item label={isAssertion ? '断言变量' : '执行条件变量（选填）'}>
            <Input
              value={rule.var ?? String(rule.target ?? '')}
              onChange={(e) => {
                if (e.target.value) patchRule({ var: e.target.value });
                else patch({ [ruleKey]: undefined });
              }}
            />
          </Form.Item>
          {Boolean(rule.var || rule.target) && (
            <>
              <Form.Item label="比较方式">
                <Select
                  value={rule.operator ?? String(rule.op ?? 'eq')}
                  options={Object.entries({
                    eq: '等于',
                    ne: '不等于',
                    exists: '存在',
                    not_exists: '不存在',
                    gt: '大于',
                    gte: '大于等于',
                    lt: '小于',
                    lte: '小于等于',
                    contains: '包含',
                    in: '属于集合',
                  }).map(([value, label]) => ({ value, label }))}
                  onChange={(operator) => patchRule({ operator })}
                />
              </Form.Item>
              <Form.Item label="预期值">
                <Input
                  value={typeof rule.expected === 'string' ? rule.expected : (JSON.stringify(rule.expected) ?? '')}
                  onChange={(e) => {
                    if ((rule.operator ?? rule.op) === 'in') {
                      patchRule({ expected: e.target.value.split(',').map((value) => value.trim()) });
                    } else {
                      patchRule({ expected: e.target.value });
                    }
                  }}
                />
              </Form.Item>
            </>
          )}
        </Form>
      ) : (
        <p className="atp-muted">选择画布上的步骤以配置。</p>
      )}
    </section>
  );
}
