/**
 * 安全扫描配置新建/编辑弹窗与克隆弹窗组件。
 */
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Form, Input, Modal, Select } from 'antd';
import { useEffect } from 'react';
import { securityTestingApi } from '../api/securityTestingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { AuthorizedTargetOut, EnvironmentOut, SecurityScanConfigOut } from '@/shared/api/types';

interface ScanFormValues {
  name: string;
  target_id: number;
  environment_id?: number | null;
  scan_mode: 'passive' | 'active';
  zap_api_url?: string;
}

export function SecurityScanFormModal({
  open,
  projectId,
  editingScan,
  targets,
  environments,
  onCancel,
  onSuccess,
}: {
  open: boolean;
  projectId: number;
  editingScan: SecurityScanConfigOut | null;
  targets: AuthorizedTargetOut[];
  environments: EnvironmentOut[];
  onCancel: () => void;
  onSuccess: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<ScanFormValues>();
  const isEdit = Boolean(editingScan);

  useEffect(() => {
    if (!open) return;
    if (editingScan) {
      form.setFieldsValue({
        name: editingScan.name,
        target_id: editingScan.target_id,
        environment_id: editingScan.environment_id ?? undefined,
        scan_mode: editingScan.scan_mode === 'active' ? 'active' : 'passive',
        zap_api_url: editingScan.zap_api_url || '',
      });
    } else {
      form.resetFields();
      form.setFieldValue('scan_mode', 'passive');
    }
  }, [open, editingScan, form]);

  const saveMutation = useMutation({
    mutationFn: (v: ScanFormValues) => {
      if (isEdit && editingScan) {
        return securityTestingApi.updateScan(projectId, editingScan.id, {
          name: v.name.trim(),
          environment_id: v.environment_id ?? null,
          scan_mode: v.scan_mode,
          zap_api_url: (v.zap_api_url ?? '').trim(),
        });
      }
      return securityTestingApi.createScan(projectId, {
        name: v.name.trim(),
        target_id: v.target_id,
        environment_id: v.environment_id ?? null,
        scan_mode: v.scan_mode,
        zap_api_url: (v.zap_api_url ?? '').trim(),
      });
    },
    onSuccess: () => {
      message.success(isEdit ? '安全扫描配置已更新' : '安全扫描配置已创建');
      onSuccess();
      onCancel();
    },
    onError: (err) => message.error(getErrorMessage(err, isEdit ? '更新配置失败' : '创建配置失败')),
  });

  return (
    <Modal
      title={isEdit ? '编辑安全扫描配置' : '新建安全扫描配置'}
      open={open}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={saveMutation.isPending}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" size="small" onFinish={(v) => saveMutation.mutate(v)}>
        <Form.Item name="name" label="配置名称" rules={[{ required: true, message: '请输入配置名称' }]}>
          <Input placeholder="例如：预发环境基线安全扫描" />
        </Form.Item>
        <Form.Item
          name="target_id"
          label={isEdit ? '项目授权目标（编辑时不可变更授权边界）' : '项目授权目标'}
          rules={[{ required: true, message: '请先在项目配置中添加授权目标' }]}
        >
          <Select
            disabled={isEdit}
            options={targets.map((t) => ({
              value: t.id,
              label: `${t.scheme}://${t.host}:${t.port}${t.allow_active_scan ? '（允许主动扫描）' : '（仅被动）'}`,
            }))}
          />
        </Form.Item>
        <Form.Item name="environment_id" label="关联环境（可选，主动扫描禁止选择生产环境）">
          <Select
            allowClear
            placeholder="请选择关联环境"
            options={environments.map((env) => ({
              value: env.id,
              label: `${env.name}${env.is_production ? '（生产环境）' : ''}`,
            }))}
          />
        </Form.Item>
        <Form.Item name="scan_mode" label="扫描模式" initialValue="passive">
          <Select
            options={[
              { value: 'passive', label: '被动扫描（安全基线）' },
              { value: 'active', label: '主动扫描（需目标授权与人工审批）' },
            ]}
          />
        </Form.Item>
        <Form.Item name="zap_api_url" label="本地 ZAP 服务地址（可选，仅限 localhost/127.0.0.1）">
          <Input placeholder="例如：http://127.0.0.1:8080" />
        </Form.Item>
      </Form>
    </Modal>
  );
}

export function SecurityScanCloneModal({
  projectId,
  cloneTarget,
  onCancel,
  onSuccess,
}: {
  projectId: number;
  cloneTarget: SecurityScanConfigOut | null;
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
      securityTestingApi.cloneScan(projectId, cloneTarget!.id, { name: v.name.trim() || null }),
    onSuccess: (created) => {
      message.success(`已克隆扫描配置：${created.name}`);
      onSuccess();
      onCancel();
    },
    onError: (err) => message.error(getErrorMessage(err, '克隆扫描配置失败')),
  });

  return (
    <Modal
      title={`克隆扫描配置 · ${cloneTarget?.name ?? ''}`}
      open={Boolean(cloneTarget)}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={cloneMutation.isPending}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" size="small" onFinish={(v) => cloneMutation.mutate(v)}>
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 12 }}
          message="克隆将保留原授权目标边界，并自动清空历史主动扫描审批记录。"
        />
        <Form.Item name="name" label="新配置名称" rules={[{ required: true, message: '请输入新名称' }]}>
          <Input placeholder="请输入克隆后的扫描配置名称" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
