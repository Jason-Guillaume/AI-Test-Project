/**
 * Web 加密认证态档案新建/编辑弹窗组件：编辑时留空密钥则保留原密文，绝不回显明文凭证。
 */
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Form, Input, Modal } from 'antd';
import { useEffect, useState } from 'react';
import { webTestingApi } from '../api/webTestingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { WebAuthProfileOut } from '@/shared/api/types';
import { FileDropQueue, type QueuedFileItem } from '@/shared/components/FileDropQueue';
import { safeJsonParse } from '@/shared/lib/formatters';

interface AuthFormValues {
  name: string;
  storage_state_json?: string;
}

export function WebAuthProfileModal({
  open,
  projectId,
  editingProfile,
  onCancel,
  onSuccess,
}: {
  open: boolean;
  projectId: number;
  editingProfile: WebAuthProfileOut | null;
  onCancel: () => void;
  onSuccess: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<AuthFormValues>();
  const [authFiles, setAuthFiles] = useState<QueuedFileItem[]>([]);
  const isEdit = Boolean(editingProfile);

  useEffect(() => {
    if (!open) return;
    setAuthFiles([]);
    if (editingProfile) {
      form.setFieldsValue({ name: editingProfile.name, storage_state_json: '' });
    } else {
      form.setFieldsValue({ name: '', storage_state_json: '{"cookies": [], "origins": []}' });
    }
  }, [open, editingProfile, form]);

  const saveMutation = useMutation({
    mutationFn: async (v: AuthFormValues) => {
      const rawJson = (v.storage_state_json ?? '').trim();
      if (isEdit) {
        let nextState: Record<string, unknown> | null = null;
        if (rawJson) {
          const parsed = safeJsonParse<Record<string, unknown>>(rawJson);
          if (!parsed.ok || typeof parsed.data !== 'object' || parsed.data === null || Array.isArray(parsed.data)) {
            throw new Error('storage_state 必须是合法的 JSON 对象');
          }
          nextState = parsed.data;
        }
        return webTestingApi.updateAuthProfile(projectId, editingProfile!.id, {
          name: v.name.trim(),
          storage_state: nextState,
        });
      }
      const parsed = safeJsonParse<Record<string, unknown>>(rawJson || '{}');
      if (!parsed.ok || typeof parsed.data !== 'object' || parsed.data === null || Array.isArray(parsed.data)) {
        throw new Error('storage_state 必须是合法的 JSON 对象');
      }
      return webTestingApi.createAuthProfile(projectId, {
        name: v.name.trim(),
        storage_state: parsed.data,
      });
    },
    onSuccess: () => {
      message.success(isEdit ? '加密认证配置已更新' : '加密认证配置已保存');
      onSuccess();
      onCancel();
    },
    onError: (err) => message.error(getErrorMessage(err, isEdit ? '更新认证配置失败' : '保存认证配置失败')),
  });

  const handleFileAdded = (added: File[]) => {
    const file = added[0];
    if (!file) return;
    void file.text().then((txt) => {
      const parsed = safeJsonParse<Record<string, unknown>>(txt);
      if (!parsed.ok || !('cookies' in parsed.data || 'origins' in parsed.data)) {
        message.warning('未检测到 cookies/origins 字段，请确认文件内容是否为标准 Playwright storage_state');
      }
      form.setFieldValue('storage_state_json', txt);
      if (!form.getFieldValue('name')) {
        form.setFieldValue('name', file.name.replace(/\.json$/i, ''));
      }
      setAuthFiles([{ uid: `${file.name}-${Date.now()}`, file, status: 'done', detail: '已加载至表单' }]);
    });
  };

  return (
    <Modal
      title={isEdit ? '编辑加密认证配置' : '导入加密认证态 (storage_state)'}
      open={open}
      width={620}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={saveMutation.isPending}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" size="small" onFinish={(v) => saveMutation.mutate(v)}>
        {isEdit && editingProfile ? (
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 12 }}
            message={`当前脱敏摘要：${editingProfile.masked_summary || '已加密存储'}`}
            description="出于安全合规要求，系统不回显已加密的明文凭证。下方内容留空将保留现有认证态密钥。"
          />
        ) : null}
        <Form.Item name="name" label="档案名称" rules={[{ required: true, message: '请输入档案名称' }]}>
          <Input placeholder="例如：测试账号 Cookie 状态" />
        </Form.Item>
        <Form.Item label={isEdit ? '上传新的 storage_state JSON（可选，留空保留原凭证）' : '上传 Playwright storage_state JSON 文件（可选）'}>
          <FileDropQueue
            accept=".json"
            maxSizeBytes={2 * 1024 * 1024}
            title="拖拽或选择 .json 认证态文件"
            hint="读取后自动校验 JSON 并回填至下方输入框，服务端加密落库"
            items={authFiles}
            onAddFiles={handleFileAdded}
            onRemove={() => setAuthFiles([])}
          />
        </Form.Item>
        <Form.Item
          name="storage_state_json"
          label="Playwright storage_state JSON"
          rules={isEdit ? [] : [{ required: true, message: '请输入或上传 storage_state JSON' }]}
        >
          <Input.TextArea
            rows={5}
            placeholder={isEdit ? '留空以保留现有加密认证态；如需替换请粘贴新的 JSON 内容' : '{"cookies": [], "origins": []}'}
          />
        </Form.Item>
      </Form>
    </Modal>
  );
}
