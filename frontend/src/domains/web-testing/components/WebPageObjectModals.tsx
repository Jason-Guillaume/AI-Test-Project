/**
 * 页面对象新建/编辑弹窗与克隆弹窗组件。
 */
import { useMutation } from '@tanstack/react-query';
import { App, Form, Input, Modal } from 'antd';
import { useEffect, useState } from 'react';
import { webTestingApi } from '../api/webTestingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { WebPageObjectOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

interface PageFormValues {
  name: string;
  url_path: string;
  description?: string;
}

export function WebPageFormModal({
  open,
  projectId,
  editingPage,
  onCancel,
  onSuccess,
}: {
  open: boolean;
  projectId: number;
  editingPage: WebPageObjectOut | null;
  onCancel: () => void;
  onSuccess: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<PageFormValues>();
  const [locatorsText, setLocatorsText] = useState('{}');

  useEffect(() => {
    if (!open) return;
    if (editingPage) {
      form.setFieldsValue({
        name: editingPage.name,
        url_path: editingPage.url_path,
        description: editingPage.description,
      });
      setLocatorsText(safeJsonStringify(editingPage.locators ?? {}));
    } else {
      form.resetFields();
      form.setFieldValue('url_path', '/');
      setLocatorsText('{}');
    }
  }, [open, editingPage, form]);

  const saveMutation = useMutation({
    mutationFn: async (v: PageFormValues) => {
      const parsed = safeJsonParse<Record<string, unknown>>(locatorsText.trim() || '{}');
      if (!parsed.ok || typeof parsed.data !== 'object' || parsed.data === null || Array.isArray(parsed.data)) {
        throw new Error('定位器映射 locators 必须是合法的 JSON 对象');
      }
      const payload = {
        name: v.name.trim(),
        url_path: (v.url_path || '/').trim(),
        description: v.description ?? '',
        locators: parsed.data,
      };
      return editingPage
        ? webTestingApi.updatePage(projectId, editingPage.id, payload)
        : webTestingApi.createPage(projectId, payload);
    },
    onSuccess: () => {
      message.success(editingPage ? '页面对象已更新' : '页面对象已创建');
      onSuccess();
      onCancel();
    },
    onError: (err) => message.error(getErrorMessage(err, editingPage ? '更新页面对象失败' : '创建页面对象失败')),
  });

  return (
    <Modal
      title={editingPage ? '编辑页面对象' : '新建页面对象'}
      open={open}
      width={620}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={saveMutation.isPending}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" size="small" onFinish={(v) => saveMutation.mutate(v)}>
        <Form.Item name="name" label="页面名称" rules={[{ required: true, message: '请输入页面名称' }]}>
          <Input placeholder="例如：订单确认页" />
        </Form.Item>
        <Form.Item name="url_path" label="相对路径" initialValue="/">
          <Input placeholder="/checkout" />
        </Form.Item>
        <Form.Item name="description" label="描述">
          <Input.TextArea rows={2} placeholder="描述页面用途与主要交互元素" />
        </Form.Item>
        <Form.Item label="语义化定位器映射 locators (JSON)">
          <CodeEditor title="locators" language="json" height={160} value={locatorsText} onChange={setLocatorsText} />
        </Form.Item>
      </Form>
    </Modal>
  );
}

export function WebPageCloneModal({
  projectId,
  cloneTarget,
  onCancel,
  onSuccess,
}: {
  projectId: number;
  cloneTarget: WebPageObjectOut | null;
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
      webTestingApi.clonePage(projectId, cloneTarget!.id, { name: v.name.trim() || null }),
    onSuccess: (created) => {
      message.success(`已克隆页面对象：${created.name}`);
      onSuccess();
      onCancel();
    },
    onError: (err) => message.error(getErrorMessage(err, '克隆页面对象失败')),
  });

  return (
    <Modal
      title={`克隆页面对象 · ${cloneTarget?.name ?? ''}`}
      open={Boolean(cloneTarget)}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={cloneMutation.isPending}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" size="small" onFinish={(v) => cloneMutation.mutate(v)}>
        <Form.Item name="name" label="新页面对象名称" rules={[{ required: true, message: '请输入新名称' }]}>
          <Input placeholder="请输入克隆后的页面对象名称" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
