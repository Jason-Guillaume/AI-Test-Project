/**
 * 缺陷分享配置与链接结果弹窗：支持设置有效期、标题与审核回写策略，并展示可复制链接（剪贴板失败时可手动复制）。
 */
import { CopyOutlined } from '@ant-design/icons';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Form, Input, InputNumber, Modal, Space, Switch } from 'antd';
import { useState } from 'react';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { copyTextWithFallback } from '@/shared/lib/fileDownload';

interface DefectShareModalProps {
  projectId: number;
  selectedIds: number[];
  open: boolean;
  onClose: () => void;
  onShared: () => void;
}

export function DefectShareModal({ projectId, selectedIds, open, onClose, onShared }: DefectShareModalProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm();
  const [createdUrl, setCreatedUrl] = useState<string | null>(null);

  const shareMutation = useMutation({
    mutationFn: (v: { title: string; expires_hours: number; require_review_before_writeback: boolean }) =>
      defectsApi.createShare(projectId, {
        title: v.title,
        defect_ids: selectedIds,
        expires_hours: v.expires_hours,
        require_review_before_writeback: v.require_review_before_writeback,
      }),
    onSuccess: async (batch) => {
      const url = `${window.location.origin}/share/defects/${batch.share_token}`;
      setCreatedUrl(url);
      const copied = await copyTextWithFallback(url);
      message[copied ? 'success' : 'info'](
        copied ? '公开分享链接已创建并复制到剪贴板' : '公开分享链接已创建，请从下方输入框手动复制',
      );
      void queryClient.invalidateQueries({ queryKey: queryKeys.defects.shares(projectId) });
      onShared();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const handleClose = () => {
    setCreatedUrl(null);
    form.resetFields();
    onClose();
  };

  return (
    <Modal
      title={`生成缺陷公开分享链接（已选 ${selectedIds.length} 条）`}
      open={open}
      onCancel={handleClose}
      destroyOnHidden
      footer={
        createdUrl ? (
          <Button type="primary" onClick={handleClose}>
            完成
          </Button>
        ) : (
          <Space>
            <Button onClick={handleClose}>取消</Button>
            <Button type="primary" loading={shareMutation.isPending} onClick={() => form.submit()}>
              创建分享链接
            </Button>
          </Space>
        )
      }
    >
      {createdUrl ? (
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Alert type="success" showIcon message="分享批次已创建，可在「公开分享批次」标签页随时吊销或审核外部反馈。" />
          <Space.Compact style={{ width: '100%' }}>
            <Input value={createdUrl} readOnly />
            <Button
              icon={<CopyOutlined />}
              onClick={async () => {
                const ok = await copyTextWithFallback(createdUrl);
                message[ok ? 'success' : 'error'](ok ? '已复制分享链接' : '复制失败，请手动选中复制');
              }}
            >
              复制
            </Button>
          </Space.Compact>
        </Space>
      ) : (
        <Form
          form={form}
          layout="vertical"
          initialValues={{
            title: `缺陷协作分享 (${selectedIds.length} 条)`,
            expires_hours: 72,
            require_review_before_writeback: true,
          }}
          onFinish={(v) => shareMutation.mutate(v)}
        >
          <Form.Item name="title" label="分享批次标题" rules={[{ required: true, message: '请输入分享标题' }]}>
            <Input />
          </Form.Item>
          <Form.Item name="expires_hours" label="链接有效期（小时）" rules={[{ required: true }]}>
            <InputNumber min={1} max={720} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item
            name="require_review_before_writeback"
            label="外部反馈先经测试人员审核再回写缺陷"
            valuePropName="checked"
          >
            <Switch />
          </Form.Item>
        </Form>
      )}
    </Modal>
  );
}
