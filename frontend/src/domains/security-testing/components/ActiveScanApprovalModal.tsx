/**
 * 主动安全扫描人工审批弹窗组件（仅非生产环境且授权目标开启 allow_active_scan 时允许审批）。
 */
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Form, Input, Modal, Radio } from 'antd';
import { useEffect } from 'react';
import { securityTestingApi } from '../api/securityTestingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { SecurityScanConfigOut } from '@/shared/api/types';

export function ActiveScanApprovalModal({
  projectId,
  approvalTarget,
  onCancel,
  onSuccess,
}: {
  projectId: number;
  approvalTarget: SecurityScanConfigOut | null;
  onCancel: () => void;
  onSuccess: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<{ approved: boolean; approval_note: string }>();

  useEffect(() => {
    if (approvalTarget) {
      form.setFieldsValue({ approved: true, approval_note: '' });
    }
  }, [approvalTarget, form]);

  const approveMutation = useMutation({
    mutationFn: (v: { approved: boolean; approval_note: string }) =>
      securityTestingApi.approveActiveScan(projectId, approvalTarget!.id, {
        approved: v.approved,
        approval_note: v.approval_note.trim(),
      }),
    onSuccess: (_, vars) => {
      message.success(vars.approved ? '主动安全扫描已审批通过' : '已驳回该主动安全扫描配置');
      onSuccess();
      onCancel();
    },
    onError: (err) => message.error(getErrorMessage(err, '主动扫描审批失败')),
  });

  return (
    <Modal
      title={`主动安全扫描审批 · ${approvalTarget?.name ?? ''}`}
      open={Boolean(approvalTarget)}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={approveMutation.isPending}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" size="small" onFinish={(v) => approveMutation.mutate(v)}>
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message="主动扫描仅允许在非生产环境且授权目标开启 allow_active_scan 时审批执行。"
        />
        <Form.Item name="approved" label="审批结论" initialValue={true}>
          <Radio.Group>
            <Radio value={true}>批准主动扫描</Radio>
            <Radio value={false}>驳回/撤销批准</Radio>
          </Radio.Group>
        </Form.Item>
        <Form.Item
          name="approval_note"
          label="审批意见"
          rules={[
            { required: true, message: '请填写审批说明' },
            { min: 2, message: '审批说明至少 2 个字符' },
          ]}
        >
          <Input.TextArea rows={3} maxLength={500} placeholder="说明扫描时间窗口、目标范围确认及应急联系人" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
