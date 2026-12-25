/**
 * 缺陷分享配置与飞书推送弹窗：支持选择飞书机器人渠道、新建渠道、临时 Webhook 与回写策略，并真实反馈飞书推送状态。
 */
import { CopyOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Form, Input, InputNumber, Modal, Radio, Select, Space, Switch } from 'antd';
import { useState } from 'react';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { pipelinesApi } from '@/domains/pipelines/api/pipelinesApi';
import { FeishuChannelModal } from '@/domains/pipelines/components/FeishuChannelModal';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { DefectShareBatchOut } from '@/shared/api/types';
import { copyTextWithFallback } from '@/shared/lib/fileDownload';

type PushMode = 'channel' | 'webhook';

interface DefectShareFormValues {
  title: string;
  expires_hours: number;
  require_review_before_writeback: boolean;
  include_attachments: boolean;
  publish_internal_attachments: boolean;
  push_mode: PushMode;
  feishu_channel_id?: number;
  feishu_webhook_url?: string;
}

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
  const [form] = Form.useForm<DefectShareFormValues>();
  const [createdBatch, setCreatedBatch] = useState<DefectShareBatchOut | null>(null);
  const [channelModalOpen, setChannelModalOpen] = useState(false);
  const pushMode = Form.useWatch('push_mode', form) ?? 'channel';
  const includeAttachments = Form.useWatch('include_attachments', form) ?? true;
  const publishInternal = Form.useWatch('publish_internal_attachments', form) ?? false;

  const channelsQuery = useQuery({
    queryKey: ['notification-channels', projectId],
    queryFn: () => pipelinesApi.listNotificationChannels(projectId),
    enabled: open && Boolean(projectId),
  });

  const attachmentSummaryQuery = useQuery({
    queryKey: ['project', projectId, 'defect-share-att-summary', [...selectedIds].sort((a, b) => a - b).join(',')],
    queryFn: () => defectsApi.getShareAttachmentSummary(projectId, selectedIds),
    enabled: open && Boolean(projectId) && selectedIds.length > 0,
  });
  const attSummary = attachmentSummaryQuery.data;

  const enabledChannels = (channelsQuery.data ?? []).filter((ch) => ch.is_enabled);
  const createdUrl = createdBatch ? `${window.location.origin}/share/defects/${createdBatch.share_token}` : null;

  const shareMutation = useMutation({
    mutationFn: (v: DefectShareFormValues) =>
      defectsApi.createShare(projectId, {
        title: v.title.trim(),
        defect_ids: selectedIds,
        expires_hours: v.expires_hours,
        require_review_before_writeback: v.require_review_before_writeback,
        include_attachments: v.include_attachments,
        publish_internal_attachments: Boolean(v.include_attachments && v.publish_internal_attachments),
        feishu_channel_id: v.push_mode === 'channel' ? (v.feishu_channel_id ?? null) : null,
        feishu_webhook_url: v.push_mode === 'webhook' ? (v.feishu_webhook_url?.trim() || null) : null,
      }),
    onSuccess: async (batch) => {
      const url = `${window.location.origin}/share/defects/${batch.share_token}`;
      setCreatedBatch(batch);
      const copied = await copyTextWithFallback(url);
      if (batch.feishu_webhook_notified) {
        message.success(copied ? '已推送至飞书群，分享链接已复制到剪贴板' : '已推送至飞书群，请手动复制下方分享链接');
      } else {
        message.info(copied ? '分享链接已创建并复制（未触发飞书推送成功）' : '分享链接已创建（未触发飞书推送成功），请手动复制');
      }
      void queryClient.invalidateQueries({ queryKey: queryKeys.defects.shares(projectId) });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defect-attachments'] });
      onShared();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const handleClose = () => {
    setCreatedBatch(null);
    form.resetFields();
    onClose();
  };

  return (
    <>
      <Modal
        title={`分享缺陷并推送至飞书（已选 ${selectedIds.length} 条）`}
        open={open}
        onCancel={handleClose}
        destroyOnHidden
        footer={
          createdBatch ? (
            <Button type="primary" onClick={handleClose}>
              完成
            </Button>
          ) : (
            <Space>
              <Button onClick={handleClose}>取消</Button>
              <Button type="primary" loading={shareMutation.isPending} onClick={() => form.submit()}>
                创建并推送
              </Button>
            </Space>
          )
        }
      >
        {createdBatch && createdUrl ? (
          <Space direction="vertical" size={12} style={{ width: '100%' }}>
            <Alert
              type={createdBatch.feishu_webhook_notified ? 'success' : 'warning'}
              showIcon
              message={
                createdBatch.feishu_webhook_notified
                  ? '已成功推送至飞书群，可在「公开分享批次」标签页随时吊销或审核外部反馈。'
                  : '公开分享链接已创建，但本次未成功推送到飞书（请确认已选择/配置启用中的飞书渠道且 Webhook 可达），你也可以复制链接手动发送。'
              }
            />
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
              include_attachments: true,
              publish_internal_attachments: false,
              push_mode: 'channel',
            }}
            onFinish={(v) => shareMutation.mutate(v)}
          >
            <Form.Item name="title" label="分享批次标题" rules={[{ required: true, message: '请输入分享标题' }]}>
              <Input maxLength={200} />
            </Form.Item>
            <Form.Item name="push_mode" label="飞书推送方式">
              <Radio.Group>
                <Radio value="channel">项目飞书渠道</Radio>
                <Radio value="webhook">临时 Webhook 地址</Radio>
              </Radio.Group>
            </Form.Item>
            {pushMode === 'channel' ? (
              <Form.Item
                label={
                  <Space size={8}>
                    <span>目标飞书群渠道</span>
                    <Button
                      type="link"
                      size="small"
                      icon={<PlusOutlined />}
                      style={{ padding: 0, height: 'auto' }}
                      onClick={() => setChannelModalOpen(true)}
                    >
                      新建飞书渠道
                    </Button>
                  </Space>
                }
                extra="不指定时，后端会自动推送给订阅了「缺陷分享推送」的启用渠道。"
              >
                <Form.Item name="feishu_channel_id" noStyle>
                  <Select
                    allowClear
                    loading={channelsQuery.isFetching}
                    placeholder={
                      enabledChannels.length > 0
                        ? '留空按订阅事件自动推送，或指定单个飞书渠道'
                        : '暂无启用渠道，点击上方「新建飞书渠道」或切换到临时 Webhook'
                    }
                    options={enabledChannels.map((ch) => ({
                      value: ch.id,
                      label: `${ch.name} (${ch.webhook_url_masked})`,
                    }))}
                  />
                </Form.Item>
              </Form.Item>
            ) : (
              <Form.Item
                name="feishu_webhook_url"
                label="临时飞书机器人 Webhook 地址"
                rules={[{ type: 'url', message: '请输入合法的飞书 Webhook URL' }]}
                extra="仅本次推送使用，不会保存为项目渠道。"
              >
                <Input placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/xxxxxxxx" />
              </Form.Item>
            )}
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
            <Form.Item
              name="include_attachments"
              label="携带已允许公开分享的附件与截图"
              valuePropName="checked"
              extra={
                attSummary && attSummary.total_count > 0
                  ? `所选缺陷共 ${attSummary.total_count} 个附件（含 ${attSummary.image_count} 张截图）：${attSummary.public_count} 个已设为可分享，${attSummary.internal_count} 个仍为「仅内部」。`
                  : '所选缺陷当前暂无附件或截图。'
              }
            >
              <Switch />
            </Form.Item>
            {includeAttachments && attSummary && attSummary.internal_count > 0 && (
              <Alert
                type={publishInternal ? 'info' : 'warning'}
                showIcon
                style={{ marginBottom: 16 }}
                message={
                  publishInternal
                    ? `创建时将同步把这 ${attSummary.internal_count} 个内部附件（含 ${attSummary.internal_image_count} 张截图）设为「可分享」并带入公开网页`
                    : `检测到 ${attSummary.internal_count} 个附件（含 ${attSummary.internal_image_count} 张截图）当前为「仅内部」，默认不会带到公开网页`
                }
                description={
                  <Form.Item
                    name="publish_internal_attachments"
                    valuePropName="checked"
                    style={{ marginBottom: 0, marginTop: 6 }}
                  >
                    <Switch
                      checkedChildren="同步公开并带图"
                      unCheckedChildren="仅带已公开项"
                    />
                  </Form.Item>
                }
              />
            )}
          </Form>
        )}
      </Modal>
      <FeishuChannelModal
        projectId={projectId}
        open={channelModalOpen}
        defaultSubscribedEvents={['defect_shared', 'defect_status_changed']}
        onClose={() => setChannelModalOpen(false)}
        onCreated={(ch) => {
          form.setFieldValue('push_mode', 'channel');
          form.setFieldValue('feishu_channel_id', ch.id);
        }}
      />
    </>
  );
}
