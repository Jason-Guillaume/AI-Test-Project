/**
 * 接口目录新建与编辑弹窗组件。
 */
import { Form, Input, Modal, Select } from 'antd';
import { useEffect } from 'react';
import type { ApiCollectionOut } from '@/shared/api/types';

export function ApiCollectionModal({
  open,
  mode,
  target,
  collections,
  loading,
  onCancel,
  onSubmit,
}: {
  open: boolean;
  mode: 'create' | 'edit';
  target?: ApiCollectionOut;
  collections: ApiCollectionOut[];
  loading: boolean;
  onCancel: () => void;
  onSubmit: (values: { name: string; parent_id?: number; description?: string }) => void;
}) {
  const [form] = Form.useForm();

  useEffect(() => {
    if (!open) return;
    if (mode === 'edit' && target) {
      form.setFieldsValue(target);
    } else {
      form.resetFields();
    }
  }, [open, mode, target, form]);

  return (
    <Modal
      title={mode === 'edit' ? '编辑接口目录' : '新建接口目录'}
      open={open}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={loading}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" onFinish={onSubmit}>
        <Form.Item name="name" label="目录名称" rules={[{ required: true, message: '请输入目录名称' }]}>
          <Input placeholder="例如：交易核心域" />
        </Form.Item>
        <Form.Item name="parent_id" label="父级目录（可选）">
          <Select
            allowClear
            options={collections
              .filter((c) => c.id !== target?.id)
              .map((c) => ({ value: c.id, label: c.name }))}
          />
        </Form.Item>
        <Form.Item name="description" label="描述">
          <Input.TextArea rows={2} />
        </Form.Item>
      </Form>
    </Modal>
  );
}
