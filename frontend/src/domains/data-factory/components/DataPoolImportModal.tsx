/**
 * 数据池导入弹窗组件：支持 JSON / CSV / Excel 文件拖拽导入或直接粘贴数据内容。
 */
import { useMutation } from '@tanstack/react-query';
import { App, Form, Input, Modal, Select } from 'antd';
import { useEffect, useState } from 'react';
import { dataFactoryApi } from '../api/dataFactoryApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { EnvironmentOut } from '@/shared/api/types';
import { FileDropQueue, type QueuedFileItem } from '@/shared/components/FileDropQueue';

function arrayBufferToBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  const chunkSize = 8192;
  let binary = '';
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

interface PoolImportFormValues {
  name: string;
  environment_id?: number | null;
  format: 'json' | 'csv' | 'excel';
  content: string;
}

export function DataPoolImportModal({
  open,
  projectId,
  environments,
  onCancel,
  onSuccess,
}: {
  open: boolean;
  projectId: number;
  environments: EnvironmentOut[];
  onCancel: () => void;
  onSuccess: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<PoolImportFormValues>();
  const [files, setFiles] = useState<QueuedFileItem[]>([]);
  const [isBase64, setIsBase64] = useState(false);

  useEffect(() => {
    if (!open) return;
    form.resetFields();
    form.setFieldsValue({ format: 'json', content: '' });
    setFiles([]);
    setIsBase64(false);
  }, [open, form]);

  const importMutation = useMutation({
    mutationFn: (v: PoolImportFormValues) =>
      dataFactoryApi.importPool(projectId, {
        name: v.name.trim(),
        environment_id: v.environment_id ?? null,
        format: v.format,
        content: v.content,
        is_base64: isBase64,
      }),
    onSuccess: (created) => {
      message.success(`数据池「${created.name}」导入成功（${created.records_json.length} 条记录）`);
      onSuccess();
      onCancel();
    },
    onError: (err) => message.error(getErrorMessage(err, '导入数据池失败')),
  });

  const handleAddFiles = (added: File[]) => {
    const file = added[0];
    if (!file) return;
    const lower = file.name.toLowerCase();
    if (!form.getFieldValue('name')) {
      form.setFieldValue('name', file.name.replace(/\.(json|csv|xlsx)$/i, ''));
    }
    if (lower.endsWith('.xlsx')) {
      void file.arrayBuffer().then((buf) => {
        form.setFieldsValue({ format: 'excel', content: arrayBufferToBase64(buf) });
        setIsBase64(true);
        setFiles([{ uid: `${file.name}-${Date.now()}`, file, status: 'done', detail: '已编码为 Excel Base64' }]);
      });
      return;
    }
    void file.text().then((txt) => {
      form.setFieldsValue({ format: lower.endsWith('.csv') ? 'csv' : 'json', content: txt });
      setIsBase64(false);
      setFiles([{ uid: `${file.name}-${Date.now()}`, file, status: 'done', detail: '已读取文本内容' }]);
    });
  };

  return (
    <Modal
      title="导入测试数据池"
      open={open}
      width={660}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={importMutation.isPending}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" size="small" onFinish={(v) => importMutation.mutate(v)}>
        <Form.Item name="name" label="数据池名称" rules={[{ required: true, message: '请输入数据池名称' }]}>
          <Input placeholder="例如：导入回归账号数据集" />
        </Form.Item>
        <Form.Item name="environment_id" label="关联环境（可选，禁止关联生产环境）">
          <Select
            allowClear
            placeholder="请选择非生产环境"
            options={environments.map((env) => ({
              value: env.id,
              label: `${env.name}${env.is_production ? '（生产环境禁止导入）' : ''}`,
            }))}
          />
        </Form.Item>
        <Form.Item name="format" label="数据格式" initialValue="json">
          <Select
            onChange={(fmt) => {
              if (fmt !== 'excel') setIsBase64(false);
            }}
            options={[
              { value: 'json', label: 'JSON 数组' },
              { value: 'csv', label: 'CSV 表格' },
              { value: 'excel', label: 'Excel (.xlsx)' },
            ]}
          />
        </Form.Item>
        <Form.Item label="上传数据文件（可选，支持 .json / .csv / .xlsx）">
          <FileDropQueue
            accept=".json,.csv,.xlsx"
            maxSizeBytes={5 * 1024 * 1024}
            title="拖拽或选择数据文件"
            hint="Excel 文件将自动转为 Base64 导入；JSON/CSV 可直接读取或粘贴"
            items={files}
            onAddFiles={handleAddFiles}
            onRemove={() => {
              setFiles([]);
              setIsBase64(false);
            }}
          />
        </Form.Item>
        <Form.Item name="content" label="导入内容（JSON / CSV 原文或 Excel Base64）" rules={[{ required: true, message: '请上传文件或输入导入内容' }]}>
          <Input.TextArea
            rows={5}
            placeholder='[{"username":"alice","phone":"13800138000"}]'
            onChange={() => {
              if (isBase64) setIsBase64(false);
            }}
          />
        </Form.Item>
      </Form>
    </Modal>
  );
}
