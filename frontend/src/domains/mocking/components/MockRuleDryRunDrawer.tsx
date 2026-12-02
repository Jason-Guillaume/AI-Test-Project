/**
 * Mock 规则干跑试跑抽屉组件（调用 POST /projects/{pid}/mock-rules/{id}/test）。
 * 不写入命中日志且不修改场景状态，完整展示各维度匹配详情与渲染后的响应体。
 */
import { PlayCircleOutlined } from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Button, Descriptions, Drawer, Form, Input, Select, Space, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { mockingApi, type MockRuleTestOut } from '../api/mockingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { MockRuleOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

interface DryRunFormValues {
  method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE' | 'HEAD' | 'OPTIONS';
  path: string;
  scenario_state?: string;
}

export function MockRuleDryRunDrawer({
  projectId,
  rule,
  onClose,
}: {
  projectId: number;
  rule: MockRuleOut | null;
  onClose: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<DryRunFormValues>();
  const [headersText, setHeadersText] = useState('{}');
  const [queryText, setQueryText] = useState('{}');
  const [bodyText, setBodyText] = useState('');
  const [result, setResult] = useState<MockRuleTestOut | null>(null);

  useEffect(() => {
    if (!rule) return;
    form.setFieldsValue({
      method: (rule.method as DryRunFormValues['method']) || 'GET',
      path: rule.path_pattern,
      scenario_state: rule.required_state ?? undefined,
    });
    setHeadersText(safeJsonStringify(rule.match_headers ?? {}));
    setQueryText(safeJsonStringify(rule.match_query ?? {}));
    setBodyText(rule.match_body ? safeJsonStringify(rule.match_body) : '');
    setResult(null);
  }, [rule, form]);

  const testMutation = useMutation({
    mutationFn: async (v: DryRunFormValues) => {
      const parsedHeaders = safeJsonParse<Record<string, string>>(headersText || '{}');
      const parsedQuery = safeJsonParse<Record<string, string>>(queryText || '{}');
      if (!parsedHeaders.ok || typeof parsedHeaders.data !== 'object' || Array.isArray(parsedHeaders.data)) {
        throw new Error('请求头 Headers 必须是合法 JSON 对象');
      }
      if (!parsedQuery.ok || typeof parsedQuery.data !== 'object' || Array.isArray(parsedQuery.data)) {
        throw new Error('查询参数 Query 必须是合法 JSON 对象');
      }
      let parsedBody: unknown = null;
      if (bodyText.trim()) {
        const res = safeJsonParse(bodyText);
        parsedBody = res.ok ? res.data : bodyText;
      }
      return mockingApi.testRule(projectId, rule!.id, {
        method: v.method,
        path: v.path.trim(),
        headers: parsedHeaders.data,
        query: parsedQuery.data,
        body: parsedBody,
        scenario_state: v.scenario_state?.trim() || null,
      });
    },
    onSuccess: (res) => {
      setResult(res);
      message.success(res.matched ? '试跑命中该 Mock 规则' : '试跑未命中，请查看匹配详情');
    },
    onError: (err) => message.error(getErrorMessage(err, '规则试跑失败')),
  });

  return (
    <Drawer
      title={`规则试跑 (Dry-Run) · ${rule?.name ?? ''}`}
      open={Boolean(rule)}
      onClose={onClose}
      width="min(760px, 100vw)"
      destroyOnHidden
      extra={
        <Button type="primary" icon={<PlayCircleOutlined />} loading={testMutation.isPending} onClick={() => form.submit()}>
          立即试跑
        </Button>
      }
    >
      <Space direction="vertical" className="atp-full-width" size={14}>
        <Alert type="info" showIcon message="干跑试跑不会写入调用日志，也不会改变 Mock 场景状态机。" />
        <Form form={form} layout="vertical" size="small" onFinish={(v) => testMutation.mutate(v)}>
          <Space.Compact className="atp-full-width">
            <Form.Item name="method" style={{ width: 120, marginBottom: 12 }}>
              <Select options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'].map((m) => ({ value: m, label: m }))} />
            </Form.Item>
            <Form.Item name="path" style={{ flex: 1, marginBottom: 12 }} rules={[{ required: true, message: '请输入测试路径' }]}>
              <Input placeholder="/v1/orders/1001" />
            </Form.Item>
          </Space.Compact>
          <Form.Item name="scenario_state" label="模拟场景状态（可选）">
            <Input placeholder="例如：INIT / PAID" />
          </Form.Item>
        </Form>

        <CodeEditor title="请求头 Headers (JSON)" language="json" height={110} value={headersText} onChange={setHeadersText} />
        <CodeEditor title="查询参数 Query (JSON)" language="json" height={110} value={queryText} onChange={setQueryText} />
        <CodeEditor title="请求体 Body (JSON 或文本，可选)" language="json" height={110} value={bodyText} onChange={setBodyText} />

        {result ? (
          <Space direction="vertical" className="atp-full-width" size={10}>
            <Alert
              type={result.matched ? 'success' : 'warning'}
              showIcon
              message={result.matched ? `规则命中 · 返回状态 ${result.status ?? '-'}（延迟 ${result.delay_ms} ms）` : '规则未命中'}
              description={
                result.match_detail.failure_reasons?.length
                  ? `未命中原因：${result.match_detail.failure_reasons.join('；')}`
                  : undefined
              }
            />
            <Descriptions bordered size="small" column={3}>
              <Descriptions.Item label="方法匹配">
                <Tag color={result.match_detail.method_matched ? 'green' : 'red'}>{result.match_detail.method_matched ? '通过' : '失败'}</Tag>
              </Descriptions.Item>
              <Descriptions.Item label="路径匹配">
                <Tag color={result.match_detail.path_matched ? 'green' : 'red'}>{result.match_detail.path_matched ? '通过' : '失败'}</Tag>
              </Descriptions.Item>
              <Descriptions.Item label="场景匹配">
                <Tag color={result.match_detail.scenario_matched ? 'green' : 'red'}>{result.match_detail.scenario_matched ? '通过' : '失败'}</Tag>
              </Descriptions.Item>
              <Descriptions.Item label="Header 匹配">
                <Tag color={result.match_detail.headers_matched ? 'green' : 'red'}>{result.match_detail.headers_matched ? '通过' : '失败'}</Tag>
              </Descriptions.Item>
              <Descriptions.Item label="Query 匹配">
                <Tag color={result.match_detail.query_matched ? 'green' : 'red'}>{result.match_detail.query_matched ? '通过' : '失败'}</Tag>
              </Descriptions.Item>
              <Descriptions.Item label="Body 匹配">
                <Tag color={result.match_detail.body_matched ? 'green' : 'red'}>{result.match_detail.body_matched ? '通过' : '失败'}</Tag>
              </Descriptions.Item>
            </Descriptions>
            <CodeEditor
              title="渲染响应体"
              language="json"
              readOnly
              height={180}
              value={safeJsonStringify(result.body)}
            />
          </Space>
        ) : null}
      </Space>
    </Drawer>
  );
}
