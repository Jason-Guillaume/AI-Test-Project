/**
 * 流水线 Allure 报告（服务端分页）与飞书通知配置/投递审计（服务端分页 + Run ID 筛选）标签页。
 */
import { CopyOutlined, DownloadOutlined, EyeOutlined, LinkOutlined, PlusOutlined, ReloadOutlined, SaveOutlined, SendOutlined } from '@ant-design/icons';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Col, Form, InputNumber, Modal, Row, Select, Space, Switch, Table, Tag, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { pipelinesApi } from '@/domains/pipelines/api/pipelinesApi';
import { FeishuChannelModal } from '@/domains/pipelines/components/FeishuChannelModal';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { PipelineOut, Schemas } from '@/shared/api/types';
import { EmptyState } from '@/shared/components/StateViews';
import { formatDateTime, safeJsonStringify } from '@/shared/lib/formatters';

interface PipelineDeliveryTabProps {
  projectId: number;
  pipeline: PipelineOut | null;
  runs?: Schemas['PipelineRunOut'][];
  channels: Schemas['NotificationChannelOut'][];
}

export function PipelineDeliveryTab({ projectId, pipeline, channels }: PipelineDeliveryTabProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm();
  const [cardPreview, setCardPreview] = useState<Schemas['PipelineCardPreviewOut'] | null>(null);
  const [channelModalOpen, setChannelModalOpen] = useState(false);
  const [deliveryPage, setDeliveryPage] = useState(1);
  const [deliveryPageSize, setDeliveryPageSize] = useState(10);
  const [deliveryRunIdFilter, setDeliveryRunIdFilter] = useState<number | undefined>(undefined);
  const [allurePage, setAllurePage] = useState(1);
  const [allurePageSize, setAllurePageSize] = useState(10);

  useEffect(() => {
    if (!pipeline) return;
    form.setFieldsValue({
      notify_channel_id: pipeline.notify_channel_id ?? undefined,
      notify_on_events: pipeline.notify_on_events ?? ['succeeded', 'failed', 'timed_out'],
      notify_mention_all: pipeline.notify_mention_all ?? false,
      report_share_ttl_hours: pipeline.report_share_ttl_hours ?? 168,
    });
  }, [pipeline, form]);

  useEffect(() => { setDeliveryPage(1); setAllurePage(1); }, [pipeline?.id]);

  const deliveriesQuery = useQuery({
    queryKey: ['pipeline-deliveries', projectId, pipeline?.id, deliveryPage, deliveryPageSize, deliveryRunIdFilter],
    queryFn: () => pipelinesApi.listDeliveries(projectId, pipeline?.id, deliveryPage, deliveryPageSize, deliveryRunIdFilter),
    enabled: Boolean(projectId && pipeline?.id),
    placeholderData: keepPreviousData,
  });

  const allureQuery = useQuery({
    queryKey: ['pipeline-allure-versions', projectId, pipeline?.id, allurePage, allurePageSize],
    queryFn: () => pipelinesApi.listAllureVersionsPaged(projectId, { pipeline_id: pipeline?.id, page: allurePage, page_size: allurePageSize }),
    enabled: Boolean(projectId && pipeline?.id),
    placeholderData: keepPreviousData,
  });

  const saveMutation = useMutation({
    mutationFn: (v: Partial<Schemas['PipelineUpdate']>) => pipelinesApi.savePipeline(projectId, pipeline!.id, v),
    onSuccess: () => { message.success('通知与报告策略已保存'); void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.list(projectId) }); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const resendMutation = useMutation({
    mutationFn: (deliveryId: number) => pipelinesApi.resendDelivery(projectId, deliveryId),
    onSuccess: (res) => { message.info(`重发完成，状态：${res.status}`); void deliveriesQuery.refetch(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const testChannelMutation = useMutation({
    mutationFn: (channelId: number) => pipelinesApi.testNotificationChannel(projectId, channelId),
    onSuccess: (res) => message.info(`通道测试结果：${res.status}${res.error_message ? `（${res.error_message}）` : ''}`),
    onError: (e) => message.error(getErrorMessage(e)),
  });

  async function openAllureShare(runId: number, copyOnly: boolean) {
    try {
      const share = await pipelinesApi.createRunShareLink(projectId, runId);
      const url = share.allure_report_url.startsWith('http') ? share.allure_report_url : `${window.location.origin}${share.allure_report_url}`;
      if (copyOnly) { await navigator.clipboard.writeText(url).catch(() => undefined); message.success('限时 Allure 报告分享链接已复制'); }
      else { window.open(url, '_blank', 'noopener,noreferrer'); }
    } catch (e) { message.error(getErrorMessage(e)); }
  }

  async function downloadAllureZip(versionId: number, runId: number) {
    try {
      const blob = await pipelinesApi.downloadAllureVersion(projectId, versionId);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a'); a.href = url; a.download = `allure_report_run_${runId}.zip`; a.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) { message.error(getErrorMessage(e)); }
  }

  return (
    <Row gutter={[16, 16]}>
      <Col xs={24} lg={10}>
        <Card
          size="small"
          title={`项目飞书通知渠道 (${channels.length})`}
          extra={<Button size="small" type="primary" icon={<PlusOutlined />} onClick={() => setChannelModalOpen(true)}>新建飞书渠道</Button>}
        >
          <Table
            size="small" rowKey="id" pagination={false} dataSource={channels}
            locale={{ emptyText: '暂无飞书渠道，点击右上角“新建飞书渠道”录入 Webhook' }}
            columns={[
              { title: '渠道名称', dataIndex: 'name' },
              { title: 'Webhook（脱敏）', dataIndex: 'webhook_url_masked', ellipsis: true },
              { title: '状态', dataIndex: 'is_enabled', width: 70, render: (v: boolean) => <Tag color={v ? 'green' : 'default'}>{v ? '启用' : '停用'}</Tag> },
              { title: '操作', width: 85, render: (_, ch) => <Button size="small" type="link" icon={<SendOutlined />} loading={testChannelMutation.isPending} onClick={() => testChannelMutation.mutate(ch.id)}>测试</Button> },
            ]}
          />
        </Card>

        <Card size="small" title="流水线绑定与报告分享策略" style={{ marginTop: 12 }}>
          {!pipeline ? <EmptyState description="选择流水线后可绑定飞书渠道与推送事件" /> : (
            <Form form={form} layout="vertical" onFinish={(v) => saveMutation.mutate(v)}>
              <Form.Item name="notify_channel_id" label="绑定飞书群通知渠道">
                <Select allowClear placeholder="选择飞书通知渠道" options={channels.map((ch) => ({ value: ch.id, label: `${ch.name} (${ch.webhook_url_masked})` }))} />
              </Form.Item>
              <Form.Item name="notify_on_events" label="触发推送事件">
                <Select mode="multiple" options={[{ value: 'succeeded', label: '执行成功' }, { value: 'failed', label: '执行失败' }, { value: 'timed_out', label: '执行超时' }]} />
              </Form.Item>
              <Form.Item name="report_share_ttl_hours" label="报告分享链接有效期（小时）"><InputNumber min={1} max={2160} style={{ width: '100%' }} /></Form.Item>
              <Form.Item name="notify_mention_all" label="卡片附带 @所有人（需显式开启）" valuePropName="checked"><Switch /></Form.Item>
              <Button type="primary" htmlType="submit" icon={<SaveOutlined />} loading={saveMutation.isPending}>保存通知策略</Button>
            </Form>
          )}
        </Card>
      </Col>

      <Col xs={24} lg={14}>
        <Card size="small" title={`已发布 Allure 在线报告 (${allureQuery.data?.total ?? 0})`}>
          <Table<Schemas['AllureVersionOut']>
            size="small" rowKey="id" loading={allureQuery.isFetching} dataSource={allureQuery.data?.items ?? []}
            pagination={{
              current: allurePage, pageSize: allurePageSize, total: allureQuery.data?.total ?? 0,
              showSizeChanger: true, pageSizeOptions: ['10', '20', '50'],
              onChange: (p, ps) => { setAllurePage(p); setAllurePageSize(ps); },
            }}
            columns={[
              { title: '版本', dataIndex: 'version_no', width: 65, render: (v: number) => `v${v}` },
              { title: 'Run', dataIndex: 'run_id', width: 70, render: (v: number | null) => (v ? `#${v}` : '-') },
              { title: '时间', dataIndex: 'created_at', width: 150, render: (v: string) => formatDateTime(v) },
              {
                title: '操作', width: 240,
                render: (_, v) => (
                  <Space size={4}>
                    {v.run_id ? (
                      <>
                        <Button size="small" type="link" icon={<LinkOutlined />} onClick={() => void openAllureShare(v.run_id!, false)}>在线查看</Button>
                        <Button size="small" type="link" icon={<CopyOutlined />} onClick={() => void openAllureShare(v.run_id!, true)}>复制链接</Button>
                      </>
                    ) : null}
                    <Button size="small" type="link" icon={<DownloadOutlined />} onClick={() => void downloadAllureZip(v.id, v.run_id ?? v.id)}>ZIP</Button>
                    {v.run_id ? (
                      <Button size="small" type="link" icon={<EyeOutlined />} onClick={() => void pipelinesApi.previewRunCard(projectId, v.run_id!).then(setCardPreview).catch((e) => message.error(getErrorMessage(e)))}>预览卡片</Button>
                    ) : null}
                  </Space>
                ),
              },
            ]}
          />
        </Card>

        <Card
          size="small" title={`飞书投递记录 (${deliveriesQuery.data?.total ?? 0})`} style={{ marginTop: 12 }}
          extra={<InputNumber size="small" min={1} placeholder="按 Run ID 筛选" style={{ width: 130 }} value={deliveryRunIdFilter} onChange={(val) => { setDeliveryRunIdFilter(typeof val === 'number' ? val : undefined); setDeliveryPage(1); }} />}
        >
          <Table
            size="small" rowKey="id" loading={deliveriesQuery.isFetching} dataSource={deliveriesQuery.data?.items ?? []}
            pagination={{
              current: deliveryPage, pageSize: deliveryPageSize, total: deliveriesQuery.data?.total ?? 0,
              showSizeChanger: true, pageSizeOptions: ['10', '20', '50'],
              onChange: (p, ps) => { setDeliveryPage(p); setDeliveryPageSize(ps); },
            }}
            columns={[
              { title: 'Run', dataIndex: 'pipeline_run_id', width: 70, render: (v: number | null) => (v ? `#${v}` : '-') },
              { title: '状态', dataIndex: 'status', width: 100, render: (v: string) => <Tag color={v === 'sent' ? 'green' : v === 'uncertain' ? 'orange' : 'red'}>{v}</Tag> },
              { title: '重试', dataIndex: 'attempt_count', width: 65 },
              { title: '时间', dataIndex: 'created_at', width: 150, render: (v: string) => formatDateTime(v) },
              { title: '说明', dataIndex: 'error_message', ellipsis: true },
              { title: '操作', width: 75, render: (_, d) => <Button size="small" type="link" icon={<ReloadOutlined />} loading={resendMutation.isPending} onClick={() => resendMutation.mutate(d.id)}>重发</Button> },
            ]}
          />
        </Card>
      </Col>

      <FeishuChannelModal projectId={projectId} open={channelModalOpen} onClose={() => setChannelModalOpen(false)} onCreated={(ch) => { if (pipeline) form.setFieldValue('notify_channel_id', ch.id); }} />
      <Modal title="飞书交互式卡片载荷预览（已脱敏）" open={Boolean(cardPreview)} onCancel={() => setCardPreview(null)} footer={null} width={680} destroyOnHidden>
        {cardPreview?.allure_report_url && <Typography.Paragraph copyable>报告链接：{cardPreview.allure_report_url}</Typography.Paragraph>}
        <pre style={{ maxHeight: 380, overflow: 'auto', fontSize: 12 }}>{safeJsonStringify(cardPreview?.card ?? {})}</pre>
      </Modal>
    </Row>
  );
}
