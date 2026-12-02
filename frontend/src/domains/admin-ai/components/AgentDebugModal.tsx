/**
 * Agent 在线沙箱调试弹窗组件（调用 POST /projects/{pid}/agents/{id}/debug）。
 */
import { BugOutlined, SendOutlined } from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Button, Form, Input, Modal, Select, Space } from 'antd';
import { useState } from 'react';
import { adminAiApi } from '../api/adminAiApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { AgentConfigOut, AgentSkillOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { safeJsonStringify } from '@/shared/lib/formatters';

export function AgentDebugModal({
  projectId,
  agent,
  skills,
  onClose,
}: {
  projectId: number;
  agent: AgentConfigOut | null;
  skills: AgentSkillOut[];
  onClose: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<{ message: string; load_skill_slugs?: string[] }>();
  const [result, setResult] = useState<Record<string, unknown> | null>(null);

  const debugMutation = useMutation({
    mutationFn: (v: { message: string; load_skill_slugs?: string[] }) =>
      adminAiApi.debugAgent(projectId, agent!.id, {
        message: v.message,
        load_skill_slugs: v.load_skill_slugs ?? [],
      }),
    onSuccess: (res) => {
      setResult(res);
      message.success('沙箱单轮调试完成');
    },
    onError: (err) => message.error(getErrorMessage(err, 'Agent 沙箱调试失败')),
  });

  const handleClose = () => {
    setResult(null);
    form.resetFields();
    onClose();
  };

  return (
    <Modal
      title={
        <Space>
          <BugOutlined />
          <span>Agent 在线沙箱调试 · {agent?.name ?? ''}</span>
        </Space>
      }
      open={Boolean(agent)}
      width={740}
      onCancel={handleClose}
      footer={
        <Space>
          <Button onClick={handleClose}>关闭</Button>
          <Button
            type="primary"
            icon={<SendOutlined />}
            loading={debugMutation.isPending}
            onClick={() => form.submit()}
          >
            发送调试请求
          </Button>
        </Space>
      }
      destroyOnHidden
    >
      <Space direction="vertical" className="atp-full-width" size={12}>
        <Alert
          type="info"
          showIcon
          message="沙箱通过平台唯一 Pydantic AI Runtime 执行单轮受控对话，严格遵守项目角色权限与工具审批策略。"
        />
        <Form form={form} layout="vertical" size="small" onFinish={(v) => debugMutation.mutate(v)}>
          <Form.Item name="load_skill_slugs" label="按需加载 Skills（可选）">
            <Select
              mode="multiple"
              allowClear
              placeholder="选择本次调试额外加载的 Skill"
              options={skills.map((s) => ({ value: s.slug, label: `${s.name} (${s.slug})` }))}
            />
          </Form.Item>
          <Form.Item
            name="message"
            label="调试输入消息"
            rules={[{ required: true, message: '请输入要测试的指令或问题' }]}
          >
            <Input.TextArea rows={3} placeholder="例如：请概述当前项目下近期的测试用例覆盖风险" />
          </Form.Item>
        </Form>

        {result ? (
          <CodeEditor
            title="沙箱响应结果（JSON）"
            language="json"
            readOnly
            height={260}
            value={safeJsonStringify(result)}
          />
        ) : null}
      </Space>
    </Modal>
  );
}
