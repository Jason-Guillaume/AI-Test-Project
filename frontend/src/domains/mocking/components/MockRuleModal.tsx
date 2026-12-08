/**
 * Mock 规则新建/编辑/克隆弹窗组件：支持路径重叠与优先级遮蔽预检、场景状态流转字段配置。
 */
import { WarningOutlined } from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Button, Col, Form, Input, InputNumber, Modal, Row, Select, Space } from 'antd';
import { useEffect, useState } from 'react';
import { mockingApi, type MockRuleOverlapCheckOut } from '../api/mockingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { MockRuleOut, Schemas } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

type MockMethod = NonNullable<Schemas['MockRuleCreate']['method']>;

interface RuleFormValues {
  name: string;
  method: MockMethod;
  path_pattern: string;
  response_status: number;
  delay_ms: number;
  scenario_name?: string | null;
  required_state?: string | null;
  next_state?: string | null;
}

export interface MockRuleModalInitial {
  name?: string;
  method?: string;
  path_pattern?: string;
  response_status?: number;
  delay_ms?: number;
  scenario_name?: string | null;
  required_state?: string | null;
  next_state?: string | null;
  response_body?: unknown;
}

const DEFAULT_BODY = '{\n  "code": 0,\n  "data": {"mocked": true}\n}';

export function MockRuleModal({
  open,
  projectId,
  editingRuleId,
  initialRule,
  initialScenarioName,
  onCancel,
  onSaved,
}: {
  open: boolean;
  projectId: number;
  editingRuleId: number | null;
  initialRule: MockRuleModalInitial | null;
  initialScenarioName?: string;
  onCancel: () => void;
  onSaved: (rule: MockRuleOut) => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<RuleFormValues>();
  const [responseBody, setResponseBody] = useState(DEFAULT_BODY);
  const [overlap, setOverlap] = useState<MockRuleOverlapCheckOut | null>(null);

  useEffect(() => {
    if (!open) return;
    setOverlap(null);
    if (initialRule) {
      form.setFieldsValue({
        name: initialRule.name ?? '',
        method: (initialRule.method as MockMethod | undefined) ?? 'GET',
        path_pattern: initialRule.path_pattern ?? '',
        response_status: initialRule.response_status ?? 200,
        delay_ms: initialRule.delay_ms ?? 0,
        scenario_name: initialRule.scenario_name ?? initialScenarioName ?? '',
        required_state: initialRule.required_state ?? '',
        next_state: initialRule.next_state ?? '',
      });
      setResponseBody(
        initialRule.response_body !== undefined ? safeJsonStringify(initialRule.response_body) : DEFAULT_BODY,
      );
    } else {
      form.resetFields();
      form.setFieldsValue({
        method: 'GET',
        response_status: 200,
        delay_ms: 0,
        scenario_name: initialScenarioName ?? '',
        required_state: initialScenarioName ? 'Started' : '',
      });
      setResponseBody(DEFAULT_BODY);
    }
  }, [open, initialRule, initialScenarioName, form]);

  const overlapMutation = useMutation({
    mutationFn: () => {
      const vals = form.getFieldsValue();
      const pattern = (vals.path_pattern ?? '').trim();
      if (!pattern) throw new Error('请先输入路径模式后再检测规则冲突');
      return mockingApi.checkOverlap(projectId, {
        rule_id: editingRuleId,
        method: vals.method || 'GET',
        path_pattern: pattern,
        scenario_name: vals.scenario_name?.trim() || null,
        required_state: vals.required_state?.trim() || null,
      });
    },
    onSuccess: (res) => setOverlap(res),
    onError: (err) => message.error(getErrorMessage(err, '冲突检查失败')),
  });

  const saveMutation = useMutation({
    mutationFn: (v: RuleFormValues) => {
      const parsed = safeJsonParse(responseBody || '{}');
      const payload = {
        name: v.name.trim(),
        method: v.method,
        path_pattern: v.path_pattern.trim(),
        response_status: v.response_status,
        delay_ms: v.delay_ms ?? 0,
        scenario_name: v.scenario_name?.trim() || null,
        required_state: v.required_state?.trim() || null,
        next_state: v.next_state?.trim() || null,
        response_body: parsed.ok ? parsed.data : responseBody,
      };
      return editingRuleId
        ? mockingApi.updateRule(projectId, editingRuleId, payload)
        : mockingApi.createRule(projectId, { ...payload, enabled: true });
    },
    onSuccess: (rule) => {
      message.success(editingRuleId ? 'Mock 规则已更新' : 'Mock 规则已创建');
      onSaved(rule);
      onCancel();
    },
    onError: (err) => message.error(getErrorMessage(err, '保存 Mock 规则失败')),
  });

  return (
    <Modal
      title={editingRuleId ? '编辑 Mock 规则' : '新建 Mock 规则'}
      open={open}
      width={680}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={saveMutation.isPending}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" size="small" onFinish={(v) => saveMutation.mutate(v)}>
        <Form.Item name="name" label="规则名称" rules={[{ required: true, message: '请输入规则名称' }]}>
          <Input placeholder="例如：支付回调成功 Mock" />
        </Form.Item>
        <Row gutter={12}>
          <Col span={7}>
            <Form.Item name="method" label="HTTP 方法" initialValue="GET">
              <Select options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'].map((m) => ({ value: m, label: m }))} />
            </Form.Item>
          </Col>
          <Col span={17}>
            <Form.Item name="path_pattern" label="路径模式" rules={[{ required: true, message: '请输入路径模式' }]}>
              <Input
                placeholder="/mock/v1/payments/{id}"
                suffix={
                  <Button
                    type="link"
                    size="small"
                    icon={<WarningOutlined />}
                    loading={overlapMutation.isPending}
                    onClick={() => overlapMutation.mutate()}
                  >
                    冲突检测
                  </Button>
                }
              />
            </Form.Item>
          </Col>
        </Row>

        {overlap ? (
          <Alert
            style={{ marginBottom: 12 }}
            showIcon
            type={overlap.is_shadowed ? 'error' : overlap.has_overlap ? 'warning' : 'success'}
            message={
              overlap.is_shadowed
                ? '规则被高优先级规则完全遮蔽（将无法命中）'
                : overlap.has_overlap
                  ? `检测到 ${overlap.conflicts.length} 条路径重叠规则`
                  : '未检测到同方法路径冲突'
            }
            description={
              overlap.conflicts.length > 0 ? (
                <Space direction="vertical" size={2}>
                  {overlap.conflicts.map((item) => (
                    <span key={item.rule_id}>
                      #{item.priority_rank} {item.name}（{item.path_pattern}）
                      {item.shadows_candidate ? ' — 优先级更高且完全覆盖当前规则' : ''}
                    </span>
                  ))}
                </Space>
              ) : undefined
            }
          />
        ) : null}

        <Row gutter={12}>
          <Col span={12}>
            <Form.Item name="response_status" label="响应状态码" initialValue={200}>
              <InputNumber min={100} max={599} style={{ width: '100%' }} />
            </Form.Item>
          </Col>
          <Col span={12}>
            <Form.Item name="delay_ms" label="模拟延迟 (ms)" initialValue={0}>
              <InputNumber min={0} max={10000} style={{ width: '100%' }} />
            </Form.Item>
          </Col>
        </Row>

        <Row gutter={12}>
          <Col span={8}>
            <Form.Item name="scenario_name" label="场景名称（可选）">
              <Input placeholder="例如：order_flow" />
            </Form.Item>
          </Col>
          <Col span={8}>
            <Form.Item name="required_state" label="前置状态（可选）">
              <Input placeholder="例如：Started" />
            </Form.Item>
          </Col>
          <Col span={8}>
            <Form.Item name="next_state" label="命中后流转状态">
              <Input placeholder="例如：PAID" />
            </Form.Item>
          </Col>
        </Row>

        <Form.Item label="响应体 (JSON)">
          <CodeEditor language="json" height={160} value={responseBody} onChange={setResponseBody} />
        </Form.Item>
      </Form>
    </Modal>
  );
}
