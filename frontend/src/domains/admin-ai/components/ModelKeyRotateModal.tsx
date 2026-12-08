/**
 * 模型 API Key 只写轮换弹窗：展示脱敏密钥状态，提交后立即清空输入且不回显明文。
 */
import { KeyOutlined } from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Descriptions, Form, Input, Modal, Space, Tag } from 'antd';
import { useEffect } from 'react';
import { adminAiApi } from '../api/adminAiApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { ModelConfigOut } from '@/shared/api/types';

export function ModelKeyRotateModal({
  orgId,
  model,
  onClose,
  onSuccess,
}: {
  orgId: number;
  model: ModelConfigOut | null;
  onClose: () => void;
  onSuccess: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<{ api_key: string }>();

  useEffect(() => {
    if (model) form.resetFields();
  }, [model, form]);

  const rotateMutation = useMutation({
    mutationFn: (apiKey: string) => adminAiApi.rotateModelKey(orgId, model!.id, apiKey.trim()),
    onSuccess: (updated) => {
      form.resetFields();
      message.success(`密钥已轮换并加密保存（当前掩码：${updated.api_key_masked || updated.masked_api_key}）`);
      onSuccess();
      onClose();
    },
    onError: (err) => message.error(getErrorMessage(err, '密钥轮换失败')),
  });

  return (
    <Modal
      title={
        <Space>
          <KeyOutlined />
          <span>轮换模型 API Key · {model?.name ?? ''}</span>
        </Space>
      }
      open={Boolean(model)}
      onCancel={() => {
        form.resetFields();
        onClose();
      }}
      onOk={() => form.submit()}
      confirmLoading={rotateMutation.isPending}
      okText="确认轮换"
      destroyOnHidden
    >
      {model ? (
        <Space direction="vertical" className="atp-full-width" size={12}>
          <Alert
            type="info"
            showIcon
            message="安全凭据只写模式：新密钥将经后端加密落库，保存后仅返回脱敏掩码，前端不缓存也不回显明文。"
          />
          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label="模型标识">{model.model_id}</Descriptions.Item>
            <Descriptions.Item label="当前密钥状态">
              <Space>
                <Tag color={model.has_api_key ? 'green' : 'warning'}>
                  {model.has_api_key ? '已配置' : '未配置'}
                </Tag>
                <span>{model.api_key_masked || model.masked_api_key || '未配置'}</span>
              </Space>
            </Descriptions.Item>
          </Descriptions>
          <Form form={form} layout="vertical" onFinish={(v) => rotateMutation.mutate(v.api_key)}>
            <Form.Item
              name="api_key"
              label="新 API Key"
              rules={[
                { required: true, message: '请输入新的 API Key' },
                { whitespace: true, message: 'API Key 不能为空白字符' },
              ]}
            >
              <Input.Password placeholder="输入新的 API Key" autoComplete="new-password" />
            </Form.Item>
          </Form>
        </Space>
      ) : null}
    </Modal>
  );
}
