/**
 * Web UI 自动化资产新建与编辑弹窗：
 * 支持步骤持久化保存、页面对象关联、认证态选择与乐观锁版本（expected_version）防覆盖。
 */
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Form, Input, Modal, Select, Space } from 'antd';
import { useEffect, useState } from 'react';
import { webTestingApi, type WebUiAssetOut } from '../api/webTestingApi';
import { WebStepsEditor } from './WebStepsEditor';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { WebAuthProfileOut, WebPageObjectOut } from '@/shared/api/types';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

interface WebAssetEditorModalProps {
  open: boolean;
  projectId: number;
  editingAsset: WebUiAssetOut | null;
  pageObjects: WebPageObjectOut[];
  authProfiles: WebAuthProfileOut[];
  onCancel: () => void;
  onSuccess: (saved: WebUiAssetOut) => void;
}

interface AssetFormValues {
  name: string;
  description?: string;
  start_url?: string;
  page_object_ids?: number[];
  auth_profile_id?: number | null;
}

export function WebAssetEditorModal({
  open, projectId, editingAsset, pageObjects, authProfiles, onCancel, onSuccess,
}: WebAssetEditorModalProps) {
  const { message } = App.useApp();
  const [form] = Form.useForm<AssetFormValues>();
  const [stepsJson, setStepsJson] = useState('[]');
  const [conflictMsg, setConflictMsg] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setConflictMsg(null);
    if (editingAsset) {
      form.setFieldsValue({
        name: editingAsset.name,
        description: editingAsset.description ?? '',
        start_url: editingAsset.start_url ?? '',
        page_object_ids: editingAsset.page_object_ids ?? [],
        auth_profile_id: editingAsset.auth_profile_id ?? undefined,
      });
      setStepsJson(safeJsonStringify(editingAsset.steps_json ?? [], 2));
    } else {
      form.resetFields();
      form.setFieldsValue({ page_object_ids: [] });
      setStepsJson(safeJsonStringify([{ action: 'assert_visible', selector: 'body' }], 2));
    }
  }, [editingAsset, form, open]);

  const saveMutation = useMutation({
    mutationFn: async (values: AssetFormValues) => {
      const parsed = safeJsonParse<Array<Record<string, unknown>>>(stepsJson || '[]');
      if (!parsed.ok || !Array.isArray(parsed.data)) {
        throw new Error('测试步骤必须是合法的 JSON 数组');
      }
      const payload = {
        name: values.name.trim(),
        description: values.description?.trim() ?? '',
        start_url: values.start_url?.trim() ?? '',
        steps_json: parsed.data,
        page_object_ids: values.page_object_ids ?? [],
        auth_profile_id: values.auth_profile_id ?? null,
      };
      if (editingAsset) {
        return webTestingApi.updateAsset(projectId, editingAsset.id, {
          ...payload,
          expected_version: editingAsset.version,
        });
      }
      return webTestingApi.createAsset(projectId, payload);
    },
    onSuccess: (saved) => {
      message.success(editingAsset ? `UI 资产「${saved.name}」已保存（v${saved.version}）` : `UI 资产「${saved.name}」已创建`);
      onSuccess(saved);
    },
    onError: (err: unknown) => {
      const msg = getErrorMessage(err, '保存 UI 自动化资产失败');
      if (msg.includes('版本') || msg.includes('409') || msg.includes('CONFLICT')) {
        setConflictMsg('该资产已被其他人更新，请关闭弹窗刷新列表后重新编辑。');
      }
      message.error(msg);
    },
  });

  return (
    <Modal
      title={editingAsset ? `编辑 UI 自动化资产 · ${editingAsset.name} (v${editingAsset.version})` : '新建 UI 自动化资产'}
      open={open}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={saveMutation.isPending}
      okText="保存资产"
      width={780}
      destroyOnHidden
    >
      <Space direction="vertical" size={12} style={{ width: '100%' }}>
        {conflictMsg ? <Alert type="warning" showIcon message={conflictMsg} /> : null}
        <Form form={form} layout="vertical" onFinish={(v) => saveMutation.mutate(v)}>
          <Form.Item name="name" label="资产名称" rules={[{ required: true, message: '请输入唯一资产名称' }]}>
            <Input placeholder="例如：登录与工作台冒烟巡检" maxLength={160} />
          </Form.Item>
          <Form.Item name="start_url" label="起始页面 URL" rules={[{ required: true, message: '请输入白名单目标起始 URL' }]}>
            <Input placeholder="https://target.example.com/login 或 {{base_url}}/login" />
          </Form.Item>
          <Form.Item name="description" label="描述 / 分类说明">
            <Input.TextArea rows={2} placeholder="可注明所属模块目录、前置条件与验证目标" />
          </Form.Item>
          <Space style={{ width: '100%' }} size={12} wrap>
            <Form.Item name="page_object_ids" label="关联页面对象" style={{ minWidth: 320, marginBottom: 8 }}>
              <Select
                mode="multiple"
                allowClear
                placeholder="选择关联的页面对象"
                options={pageObjects.map((p) => ({ value: p.id, label: `${p.name} (${p.url_path || '/'})` }))}
              />
            </Form.Item>
            <Form.Item name="auth_profile_id" label="默认加密认证态" style={{ minWidth: 220, marginBottom: 8 }}>
              <Select
                allowClear
                placeholder="可选：绑定认证态"
                options={authProfiles.map((a) => ({ value: a.id, label: a.name }))}
              />
            </Form.Item>
          </Space>
        </Form>
        <WebStepsEditor value={stepsJson} onChange={setStepsJson} pageObjects={pageObjects} />
      </Space>
    </Modal>
  );
}
