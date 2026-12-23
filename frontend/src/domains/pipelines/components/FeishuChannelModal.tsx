/**
 * 新建飞书机器人通知渠道弹窗：加密落库 Webhook URL 与可选加签密钥。
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { App, Checkbox, Form, Input, Modal, Switch } from 'antd';
import { pipelinesApi } from '@/domains/pipelines/api/pipelinesApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { Schemas } from '@/shared/api/types';

type SubscribedEvent = NonNullable<Schemas['NotificationChannelCreate']['subscribed_events']>[number];

const EVENT_OPTIONS: Array<{ value: SubscribedEvent; label: string }> = [
  { value: 'job_failed', label: '流水线/任务失败' },
  { value: 'defect_shared', label: '缺陷分享推送' },
  { value: 'defect_status_changed', label: '缺陷状态变更' },
];

interface FeishuChannelModalProps {
  projectId: number;
  open: boolean;
  onClose: () => void;
  onCreated?: (channel: Schemas['NotificationChannelOut']) => void;
  defaultSubscribedEvents?: SubscribedEvent[];
}

export function FeishuChannelModal({
  projectId,
  open,
  onClose,
  onCreated,
  defaultSubscribedEvents = ['job_failed'],
}: FeishuChannelModalProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm();

  const handleClose = () => {
    form.resetFields();
    onClose();
  };

  const createMutation = useMutation({
    mutationFn: (v: {
      name: string;
      webhook_url: string;
      signing_secret?: string;
      subscribed_events?: SubscribedEvent[];
      is_enabled?: boolean;
    }) =>
      pipelinesApi.createNotificationChannel(projectId, {
        name: v.name.trim(),
        channel_type: 'feishu_bot',
        webhook_url: v.webhook_url.trim(),
        signing_secret: v.signing_secret?.trim() || null,
        subscribed_events: v.subscribed_events?.length ? v.subscribed_events : defaultSubscribedEvents,
        is_enabled: v.is_enabled ?? true,
      }),
    onSuccess: (created) => {
      message.success(`飞书通知渠道「${created.name}」已创建`);
      void queryClient.invalidateQueries({ queryKey: ['notification-channels', projectId] });
      onCreated?.(created);
      handleClose();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Modal
      title="新建飞书通知渠道"
      open={open}
      onCancel={handleClose}
      onOk={() => form.submit()}
      confirmLoading={createMutation.isPending}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" onFinish={(v) => createMutation.mutate(v)}>
        <Form.Item
          name="name"
          label="渠道名称"
          rules={[
            { required: true, message: '请输入渠道名称' },
            { min: 2, message: '渠道名称至少 2 个字符' },
          ]}
        >
          <Input placeholder="例如：接口回归飞书告警群" />
        </Form.Item>
        <Form.Item
          name="webhook_url"
          label="飞书机器人 Webhook 地址"
          rules={[
            { required: true, message: '请输入飞书 Webhook 地址' },
            { type: 'url', message: '请输入合法的 HTTPS Webhook 地址' },
          ]}
        >
          <Input placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/xxxxxxxx" />
        </Form.Item>
        <Form.Item name="signing_secret" label="加签密钥（可选，加密存储）">
          <Input.Password placeholder="若飞书机器人开启了签名校验，请在此填入密钥" />
        </Form.Item>
        <Form.Item
          name="subscribed_events"
          label="订阅通知事件"
          initialValue={defaultSubscribedEvents}
        >
          <Checkbox.Group options={EVENT_OPTIONS} />
        </Form.Item>
        <Form.Item name="is_enabled" label="启用渠道" valuePropName="checked" initialValue={true}>
          <Switch />
        </Form.Item>
      </Form>
    </Modal>
  );
}
