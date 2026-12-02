/**
 * Agent 团队新建与编辑弹窗组件：
 * 配置角色绑定、Supervisor/Planner/Reviewer 模型路由策略、并发、Token/成本预算、超时、最大节点与返修轮次。
 */
import { Col, Form, Input, InputNumber, Modal, Row, Select, Switch } from 'antd';
import { useEffect } from 'react';
import type { AgentTeamOut, AgentTeamPayload, RoleModelPolicy } from '../api/teamsApi';
import type { AgentConfigOut } from '@/shared/api/types';

const ROUTING_TAG_OPTIONS = [
  { value: 'fast_chat', label: 'fast_chat（快速响应）' },
  { value: 'reasoning', label: 'reasoning（深度推理）' },
  { value: 'coding', label: 'coding（代码/脚本）' },
  { value: 'review', label: 'review（独立复审）' },
  { value: 'long_context', label: 'long_context（长上下文）' },
];

interface TeamFormValues {
  name: string;
  slug?: string;
  description?: string;
  supervisor_agent_id?: number;
  planner_agent_id?: number;
  reviewer_agent_id?: number;
  worker_agent_ids?: number[];
  supervisor_tag?: string;
  planner_tag?: string;
  reviewer_tag?: string;
  max_concurrency: number;
  token_budget: number;
  cost_budget_usd: number;
  timeout_seconds: number;
  max_nodes: number;
  max_rework_rounds: number;
  enabled: boolean;
  is_default: boolean;
  change_note?: string;
}

const DEFAULT_VALUES: Partial<TeamFormValues> = {
  supervisor_tag: 'fast_chat',
  planner_tag: 'reasoning',
  reviewer_tag: 'review',
  max_concurrency: 3,
  token_budget: 120000,
  cost_budget_usd: 5,
  timeout_seconds: 1800,
  max_nodes: 12,
  max_rework_rounds: 2,
  enabled: true,
  is_default: false,
};

function readTag(policies: Record<string, unknown> | undefined, role: string, fallback: string): string {
  const raw = policies?.[role];
  if (raw && typeof raw === 'object' && 'routing_tag' in raw) {
    return String((raw as RoleModelPolicy).routing_tag || fallback);
  }
  return fallback;
}

export function TeamEditorModal({
  open,
  editingTeam,
  agents,
  loading,
  onCancel,
  onSubmit,
}: {
  open: boolean;
  editingTeam: AgentTeamOut | null;
  agents: AgentConfigOut[];
  loading: boolean;
  onCancel: () => void;
  onSubmit: (payload: AgentTeamPayload) => void;
}) {
  const [form] = Form.useForm<TeamFormValues>();

  useEffect(() => {
    if (!open) return;
    if (!editingTeam) {
      form.resetFields();
      form.setFieldsValue(DEFAULT_VALUES);
      return;
    }
    form.setFieldsValue({
      name: editingTeam.name,
      slug: editingTeam.slug,
      description: editingTeam.description,
      supervisor_agent_id: editingTeam.supervisor_agent_id ?? undefined,
      planner_agent_id: editingTeam.planner_agent_id ?? undefined,
      reviewer_agent_id: editingTeam.reviewer_agent_id ?? undefined,
      worker_agent_ids: editingTeam.worker_agent_ids ?? [],
      supervisor_tag: readTag(editingTeam.role_model_policies_json, 'supervisor', 'fast_chat'),
      planner_tag: readTag(editingTeam.role_model_policies_json, 'planner', 'reasoning'),
      reviewer_tag: readTag(editingTeam.role_model_policies_json, 'reviewer', 'review'),
      max_concurrency: editingTeam.max_concurrency,
      token_budget: editingTeam.token_budget,
      cost_budget_usd: editingTeam.cost_budget_usd,
      timeout_seconds: editingTeam.timeout_seconds,
      max_nodes: editingTeam.max_nodes,
      max_rework_rounds: editingTeam.max_rework_rounds,
      enabled: editingTeam.enabled,
      is_default: editingTeam.is_default,
      change_note: '',
    });
  }, [open, editingTeam, form]);

  const agentOptions = agents.map((a) => ({ value: a.id, label: `${a.name} (${a.slug})` }));

  const handleFinish = (v: TeamFormValues) => {
    onSubmit({
      name: v.name.trim(),
      slug: editingTeam ? undefined : v.slug?.trim() || null,
      description: v.description ?? '',
      supervisor_agent_id: v.supervisor_agent_id ?? null,
      planner_agent_id: v.planner_agent_id ?? null,
      reviewer_agent_id: v.reviewer_agent_id ?? null,
      worker_agent_ids: v.worker_agent_ids ?? [],
      role_model_policies_json: {
        supervisor: { routing_tag: v.supervisor_tag || 'fast_chat' },
        planner: { routing_tag: v.planner_tag || 'reasoning' },
        reviewer: { routing_tag: v.reviewer_tag || 'review' },
      },
      max_concurrency: v.max_concurrency,
      token_budget: v.token_budget,
      cost_budget_usd: v.cost_budget_usd,
      timeout_seconds: v.timeout_seconds,
      max_nodes: v.max_nodes,
      max_rework_rounds: v.max_rework_rounds,
      enabled: v.enabled,
      is_default: v.is_default,
      change_note: v.change_note?.trim() || undefined,
    });
  };

  return (
    <Modal
      title={editingTeam ? `编辑 Agent 团队 · ${editingTeam.name}` : '新建 Agent 团队'}
      open={open}
      width={720}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={loading}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" size="small" onFinish={handleFinish}>
        <Row gutter={12}>
          <Col span={12}>
            <Form.Item name="name" label="团队名称" rules={[{ required: true, message: '请输入团队名称' }]}>
              <Input placeholder="例如：核心接口回归协作团队" />
            </Form.Item>
          </Col>
          <Col span={12}>
            <Form.Item name="slug" label="唯一标识 Slug">
              <Input disabled={Boolean(editingTeam)} placeholder="留空自动生成" />
            </Form.Item>
          </Col>
        </Row>
        <Form.Item name="description" label="团队职责说明">
          <Input.TextArea rows={2} placeholder="说明适用业务场景、审批策略与协作边界" />
        </Form.Item>
        <Row gutter={12}>
          <Col span={8}><Form.Item name="supervisor_agent_id" label="Supervisor Agent"><Select allowClear options={agentOptions} /></Form.Item></Col>
          <Col span={8}><Form.Item name="planner_agent_id" label="Planner Agent"><Select allowClear options={agentOptions} /></Form.Item></Col>
          <Col span={8}><Form.Item name="reviewer_agent_id" label="Reviewer Agent"><Select allowClear options={agentOptions} /></Form.Item></Col>
        </Row>
        <Form.Item name="worker_agent_ids" label="单层 Worker 池（严禁递归派生）">
          <Select mode="multiple" allowClear options={agentOptions} placeholder="选择允许调度的专业 Worker 模板" />
        </Form.Item>
        <Row gutter={12}>
          <Col span={8}><Form.Item name="supervisor_tag" label="Supervisor 模型策略"><Select options={ROUTING_TAG_OPTIONS} /></Form.Item></Col>
          <Col span={8}><Form.Item name="planner_tag" label="Planner 模型策略"><Select options={ROUTING_TAG_OPTIONS} /></Form.Item></Col>
          <Col span={8}><Form.Item name="reviewer_tag" label="Reviewer 模型策略"><Select options={ROUTING_TAG_OPTIONS} /></Form.Item></Col>
        </Row>
        <Row gutter={12}>
          <Col span={8}><Form.Item name="max_concurrency" label="最大并发 (1~16)"><InputNumber min={1} max={16} precision={0} className="atp-full-width" /></Form.Item></Col>
          <Col span={8}><Form.Item name="token_budget" label="Token 预算"><InputNumber min={1024} max={2000000} step={10000} precision={0} className="atp-full-width" /></Form.Item></Col>
          <Col span={8}><Form.Item name="cost_budget_usd" label="成本预算 (USD)"><InputNumber min={0} max={1000} step={0.5} className="atp-full-width" /></Form.Item></Col>
        </Row>
        <Row gutter={12}>
          <Col span={8}><Form.Item name="timeout_seconds" label="超时上限 (秒)"><InputNumber min={10} max={86400} precision={0} className="atp-full-width" /></Form.Item></Col>
          <Col span={8}><Form.Item name="max_nodes" label="最大节点数 (1~50)"><InputNumber min={1} max={50} precision={0} className="atp-full-width" /></Form.Item></Col>
          <Col span={8}><Form.Item name="max_rework_rounds" label="最大返修轮次 (0~5)"><InputNumber min={0} max={5} precision={0} className="atp-full-width" /></Form.Item></Col>
        </Row>
        <Row gutter={12}>
          <Col span={6}><Form.Item name="enabled" label="启用团队" valuePropName="checked"><Switch /></Form.Item></Col>
          <Col span={6}><Form.Item name="is_default" label="设为默认" valuePropName="checked"><Switch /></Form.Item></Col>
          {editingTeam ? (
            <Col span={12}><Form.Item name="change_note" label="变更说明"><Input placeholder="例如：调高并发与预算上限" /></Form.Item></Col>
          ) : null}
        </Row>
      </Form>
    </Modal>
  );
}
