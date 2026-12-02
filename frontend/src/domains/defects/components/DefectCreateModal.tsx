/**
 * 新建缺陷弹窗：提供缺陷标题、严重程度、优先级、归类与复现步骤登记。
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { App, Form, Input, Modal, Select, Space } from 'antd';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';

interface DefectCreateFormValues {
  title: string;
  severity: 'critical' | 'high' | 'medium' | 'low';
  priority: 'P0' | 'P1' | 'P2' | 'P3';
  category?: 'functional' | 'api' | 'ui' | 'security' | 'performance';
  reproduction_steps?: string;
}

interface DefectCreateModalProps {
  projectId: number;
  open: boolean;
  onClose: () => void;
}

export function DefectCreateModal({ projectId, open, onClose }: DefectCreateModalProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm<DefectCreateFormValues>();

  const createMutation = useMutation({
    mutationFn: (v: DefectCreateFormValues) =>
      defectsApi.create(projectId, {
        title: v.title,
        module_name: '',
        severity: v.severity,
        priority: v.priority,
        category: v.category ?? 'functional',
        reproduction_steps: v.reproduction_steps ?? '',
        actual_result: '',
        expected_result: '',
      }),
    onSuccess: () => {
      message.success('缺陷已提交');
      form.resetFields();
      onClose();
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Modal
      title="新建缺陷"
      open={open}
      onCancel={onClose}
      onOk={() => form.submit()}
      confirmLoading={createMutation.isPending}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" onFinish={(v) => createMutation.mutate(v)}>
        <Form.Item name="title" label="缺陷标题" rules={[{ required: true, message: '请输入缺陷标题' }]}>
          <Input placeholder="简要描述问题现象" />
        </Form.Item>
        <Space size={12}>
          <Form.Item name="severity" label="严重程度" initialValue="medium" style={{ width: 150 }}>
            <Select
              options={[
                { value: 'critical', label: '致命' },
                { value: 'high', label: '高' },
                { value: 'medium', label: '中' },
                { value: 'low', label: '低' },
              ]}
            />
          </Form.Item>
          <Form.Item name="priority" label="优先级" initialValue="P1" style={{ width: 120 }}>
            <Select options={['P0', 'P1', 'P2', 'P3'].map((v) => ({ value: v, label: v }))} />
          </Form.Item>
          <Form.Item name="category" label="缺陷归类" initialValue="functional" style={{ width: 150 }}>
            <Select
              options={[
                { value: 'functional', label: '功能' },
                { value: 'api', label: '接口' },
                { value: 'ui', label: 'UI' },
                { value: 'security', label: '安全' },
                { value: 'performance', label: '性能' },
              ]}
            />
          </Form.Item>
        </Space>
        <Form.Item name="reproduction_steps" label="复现步骤">
          <Input.TextArea rows={4} placeholder="1. 前置条件&#10;2. 操作步骤&#10;3. 实际现象与预期对比" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
