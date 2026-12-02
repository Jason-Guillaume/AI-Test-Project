/**
 * Agent 角色模板新建与编辑弹窗组件：
 * 配置角色类型、Prompt、工具/技能白名单、调用次数、Token 预算与高风险审批策略。
 */
import { Col, Form, Input, InputNumber, Modal, Row, Select, Switch } from 'antd';
import { useEffect } from 'react';
import type { AgentConfigPayload, PlatformToolItem } from '../api/adminAiApi';
import type { AgentConfigOut, AgentSkillOut } from '@/shared/api/types';

export function AgentEditorModal({
  open,
  editingAgent,
  tools,
  skills,
  loading,
  onCancel,
  onSubmit,
}: {
  open: boolean;
  editingAgent: AgentConfigOut | null;
  tools: PlatformToolItem[];
  skills: AgentSkillOut[];
  loading: boolean;
  onCancel: () => void;
  onSubmit: (payload: AgentConfigPayload & { slug: string }) => void;
}) {
  const [form] = Form.useForm<AgentConfigPayload & { slug: string }>();

  useEffect(() => {
    if (!open) return;
    if (editingAgent) {
      form.setFieldsValue({
        name: editingAgent.name,
        slug: editingAgent.slug,
        role_type: (editingAgent.role_type as AgentConfigPayload['role_type']) || 'worker',
        version: editingAgent.version,
        description: editingAgent.description,
        system_prompt: editingAgent.system_prompt,
        allowed_tools: editingAgent.allowed_tools ?? [],
        allowed_skills: editingAgent.allowed_skills ?? [],
        max_model_calls: editingAgent.max_model_calls,
        max_tool_calls: editingAgent.max_tool_calls,
        token_budget: editingAgent.token_budget,
        timeout_seconds: editingAgent.timeout_seconds,
        require_approval_for_side_effects: editingAgent.require_approval_for_side_effects,
        enabled: editingAgent.enabled,
      });
    } else {
      form.resetFields();
      form.setFieldsValue({
        role_type: 'worker',
        version: '1.0.0',
        allowed_tools: [],
        allowed_skills: [],
        max_model_calls: 8,
        max_tool_calls: 12,
        token_budget: 16000,
        timeout_seconds: 60,
        require_approval_for_side_effects: true,
        enabled: true,
      });
    }
  }, [open, editingAgent, form]);

  return (
    <Modal
      title={editingAgent ? `编辑 Agent 模板 · ${editingAgent.name}` : '新建 Agent 角色模板'}
      open={open}
      width={720}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={loading}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" size="small" onFinish={onSubmit}>
        <Row gutter={12}>
          <Col span={10}>
            <Form.Item name="name" label="Agent 名称" rules={[{ required: true, message: '请输入名称' }]}>
              <Input placeholder="例如：API 契约测试专家" />
            </Form.Item>
          </Col>
          <Col span={8}>
            <Form.Item name="slug" label="唯一标识 Slug" rules={[{ required: true, message: '请输入 Slug' }]}>
              <Input disabled={Boolean(editingAgent)} placeholder="api-contract-worker" />
            </Form.Item>
          </Col>
          <Col span={6}>
            <Form.Item name="role_type" label="角色类型">
              <Select
                options={[
                  { value: 'supervisor', label: 'Supervisor' },
                  { value: 'planner', label: 'Planner' },
                  { value: 'worker', label: 'Worker' },
                  { value: 'reviewer', label: 'Reviewer' },
                ]}
              />
            </Form.Item>
          </Col>
        </Row>
        <Row gutter={12}>
          <Col span={18}>
            <Form.Item name="description" label="能力说明">
              <Input placeholder="简要描述该角色模板的职责与专长" />
            </Form.Item>
          </Col>
          <Col span={6}>
            <Form.Item name="version" label="版本号">
              <Input placeholder="1.0.0" />
            </Form.Item>
          </Col>
        </Row>
        <Form.Item name="system_prompt" label="系统提示词 (System Prompt)">
          <Input.TextArea rows={4} placeholder="定义角色行为边界、输出结构与质量约束" />
        </Form.Item>
        <Row gutter={12}>
          <Col span={12}>
            <Form.Item name="allowed_tools" label="授权内置工具白名单">
              <Select
                mode="multiple"
                allowClear
                placeholder="留空按角色默认限制"
                options={tools.map((t) => ({ value: t.name, label: `${t.name} (${t.risk_level ?? 'low'})` }))}
              />
            </Form.Item>
          </Col>
          <Col span={12}>
            <Form.Item name="allowed_skills" label="授权技能 (Skills)">
              <Select
                mode="multiple"
                allowClear
                placeholder="按需动态加载的技能标识"
                options={skills.map((s) => ({ value: s.slug, label: `${s.name} (${s.slug})` }))}
              />
            </Form.Item>
          </Col>
        </Row>
        <Row gutter={12}>
          <Col span={6}>
            <Form.Item name="max_model_calls" label="最大模型调用">
              <InputNumber min={1} max={50} precision={0} style={{ width: '100%' }} />
            </Form.Item>
          </Col>
          <Col span={6}>
            <Form.Item name="max_tool_calls" label="最大工具调用">
              <InputNumber min={1} max={100} precision={0} style={{ width: '100%' }} />
            </Form.Item>
          </Col>
          <Col span={6}>
            <Form.Item name="token_budget" label="Token 预算">
              <InputNumber min={1024} max={1000000} step={2000} precision={0} style={{ width: '100%' }} />
            </Form.Item>
          </Col>
          <Col span={6}>
            <Form.Item name="timeout_seconds" label="超时 (秒)">
              <InputNumber min={5} max={600} precision={0} style={{ width: '100%' }} />
            </Form.Item>
          </Col>
        </Row>
        <Row gutter={16}>
          <Col span={12}>
            <Form.Item name="require_approval_for_side_effects" label="高风险写操作强制人工审批" valuePropName="checked">
              <Switch />
            </Form.Item>
          </Col>
          <Col span={12}>
            <Form.Item name="enabled" label="启用状态" valuePropName="checked">
              <Switch />
            </Form.Item>
          </Col>
        </Row>
      </Form>
    </Modal>
  );
}
