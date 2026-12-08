/**
 * 数据模板新建/编辑弹窗与克隆弹窗组件。
 */
import { useMutation } from '@tanstack/react-query';
import { App, Form, Input, Modal } from 'antd';
import { useEffect, useState } from 'react';
import { dataFactoryApi } from '../api/dataFactoryApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { DataTemplateOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

const DEFAULT_SCHEMA_JSON = `{
  "username": "name",
  "phone": "phone",
  "email": "email",
  "amount": { "type": "int", "min": 1, "max": 9999 }
}`;

export function DataTemplateFormModal({
  open,
  projectId,
  editingTemplate,
  onCancel,
  onSuccess,
}: {
  open: boolean;
  projectId: number;
  editingTemplate: DataTemplateOut | null;
  onCancel: () => void;
  onSuccess: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<{ name: string; description?: string }>();
  const [schemaText, setSchemaText] = useState(DEFAULT_SCHEMA_JSON);
  const [cleanupText, setCleanupText] = useState('{}');
  const isEdit = Boolean(editingTemplate);

  useEffect(() => {
    if (!open) return;
    if (editingTemplate) {
      form.setFieldsValue({
        name: editingTemplate.name,
        description: editingTemplate.description,
      });
      setSchemaText(safeJsonStringify(editingTemplate.schema_spec ?? {}));
      setCleanupText(safeJsonStringify(editingTemplate.cleanup_config ?? {}));
    } else {
      form.resetFields();
      setSchemaText(DEFAULT_SCHEMA_JSON);
      setCleanupText('{}');
    }
  }, [open, editingTemplate, form]);

  const saveMutation = useMutation({
    mutationFn: async (v: { name: string; description?: string }) => {
      const parsedSchema = safeJsonParse<Record<string, unknown>>(schemaText || '{}');
      if (!parsedSchema.ok || typeof parsedSchema.data !== 'object' || Array.isArray(parsedSchema.data) || parsedSchema.data === null) {
        throw new Error('字段规则 schema_spec 必须是合法的 JSON 对象');
      }
      const parsedCleanup = safeJsonParse<Record<string, unknown>>(cleanupText || '{}');
      if (!parsedCleanup.ok || typeof parsedCleanup.data !== 'object' || Array.isArray(parsedCleanup.data) || parsedCleanup.data === null) {
        throw new Error('清理配置 cleanup_config 必须是合法的 JSON 对象');
      }
      const payload = {
        name: v.name.trim(),
        description: v.description ?? '',
        schema_spec: parsedSchema.data,
        cleanup_config: parsedCleanup.data,
      };
      return editingTemplate
        ? dataFactoryApi.updateTemplate(projectId, editingTemplate.id, payload)
        : dataFactoryApi.createTemplate(projectId, payload);
    },
    onSuccess: () => {
      message.success(isEdit ? '数据模板已更新' : '数据模板已创建');
      onSuccess();
      onCancel();
    },
    onError: (err) => message.error(getErrorMessage(err, isEdit ? '更新模板失败' : '创建模板失败')),
  });

  return (
    <Modal
      title={isEdit ? '编辑数据模板' : '新建数据模板'}
      open={open}
      width={680}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={saveMutation.isPending}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" size="small" onFinish={(v) => saveMutation.mutate(v)}>
        <Form.Item name="name" label="模板名称" rules={[{ required: true, message: '请输入模板名称' }]}>
          <Input placeholder="例如：标准注册用户数据模板" />
        </Form.Item>
        <Form.Item name="description" label="模板说明">
          <Input placeholder="描述业务用途与数据范围" />
        </Form.Item>
        <Form.Item label="字段生成规则 schema_spec (JSON)">
          <CodeEditor title="schema_spec" language="json" height={190} value={schemaText} onChange={setSchemaText} />
        </Form.Item>
        <Form.Item label="后置清理配置 cleanup_config (JSON，可选)">
          <CodeEditor title="cleanup_config" language="json" height={110} value={cleanupText} onChange={setCleanupText} />
        </Form.Item>
      </Form>
    </Modal>
  );
}

export function DataTemplateCloneModal({
  projectId,
  cloneTarget,
  onCancel,
  onSuccess,
}: {
  projectId: number;
  cloneTarget: DataTemplateOut | null;
  onCancel: () => void;
  onSuccess: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<{ name: string }>();

  useEffect(() => {
    if (cloneTarget) {
      form.setFieldsValue({ name: `${cloneTarget.name} 副本` });
    }
  }, [cloneTarget, form]);

  const cloneMutation = useMutation({
    mutationFn: (v: { name: string }) =>
      dataFactoryApi.cloneTemplate(projectId, cloneTarget!.id, { name: v.name.trim() || null }),
    onSuccess: (created) => {
      message.success(`已克隆数据模板：${created.name}`);
      onSuccess();
      onCancel();
    },
    onError: (err) => message.error(getErrorMessage(err, '克隆模板失败')),
  });

  return (
    <Modal
      title={`克隆数据模板 · ${cloneTarget?.name ?? ''}`}
      open={Boolean(cloneTarget)}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={cloneMutation.isPending}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" size="small" onFinish={(v) => cloneMutation.mutate(v)}>
        <Form.Item name="name" label="新模板名称" rules={[{ required: true, message: '请输入新名称' }]}>
          <Input placeholder="请输入克隆后的模板名称" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
