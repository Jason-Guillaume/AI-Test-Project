/**
 * 通知中心页面：站内通知（已读/未读/批量已读）+ 飞书机器人业务渠道管理与投递审计。
 */
import { CheckOutlined, PlusOutlined } from '@ant-design/icons';
import {
  ModalForm,
  ProFormCheckbox,
  ProFormText,
  ProTable,
  type ActionType,
  type ProColumns,
} from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { App, Badge, Button, Popconfirm, Space, Table, Tabs, Tag } from 'antd';
import dayjs from 'dayjs';
import { useRef, useState } from 'react';
import { getErrorMessage } from '@/api/client';
import {
  notificationsApi,
  type NotificationChannelItem,
  type NotificationDeliveryItem,
  type NotificationItem,
} from '@/api/quality';
import { PageShell } from '@/components/PageShell';
import { ProjectSelector } from '@/components/ProjectSelector';
import { EmptyView } from '@/components/StatusView';

const EVENT_OPTIONS = [
  { label: '任务失败', value: 'job_failed' },
  { label: '测试计划执行', value: 'test_plan_run' },
  { label: '缺陷状态变更', value: 'defect_status_changed' },
  { label: '缺陷飞书分享', value: 'defect_shared' },
  { label: '回收站删除审批', value: 'recycle_purge_request' },
];

export function NotificationsPage() {
  const { message } = App.useApp();
  const actionRef = useRef<ActionType | undefined>(undefined);
  const [projectId, setProjectId] = useState<number | null>(null);

  const summaryQuery = useQuery({
    queryKey: ['notifications-summary', projectId],
    queryFn: () => notificationsApi.summary(projectId ?? undefined),
  });

  const channelsQuery = useQuery({
    queryKey: ['notification-channels', projectId],
    queryFn: () => notificationsApi.listChannels(projectId!),
    enabled: projectId !== null,
  });

  const deliveriesQuery = useQuery({
    queryKey: ['notification-deliveries', projectId],
    queryFn: () => notificationsApi.listDeliveries(projectId!),
    enabled: projectId !== null,
  });

  const notifColumns: ProColumns<NotificationItem>[] = [
    {
      title: '状态',
      dataIndex: 'is_read',
      width: 90,
      valueType: 'select',
      valueEnum: {
        false: { text: '未读', status: 'Error' },
        true: { text: '已读', status: 'Success' },
      },
      render: (_, r) => (r.is_read ? <Tag>已读</Tag> : <Tag color="red">未读</Tag>),
    },
    { title: '事件类型', dataIndex: 'event_type', width: 150, search: false, render: (v) => <Tag color="blue">{v}</Tag> },
    { title: '标题', dataIndex: 'title', search: false },
    { title: '内容（已脱敏）', dataIndex: 'content', search: false, ellipsis: true },
    {
      title: '时间',
      dataIndex: 'created_at',
      width: 170,
      search: false,
      render: (_, r) => dayjs(r.created_at).format('YYYY-MM-DD HH:mm:ss'),
    },
    {
      title: '操作',
      valueType: 'option',
      width: 100,
      render: (_, r) =>
        !r.is_read
          ? [
              <a
                key="read"
                onClick={async () => {
                  await notificationsApi.markRead(r.id);
                  message.success('已标记为已读');
                  void summaryQuery.refetch();
                  void actionRef.current?.reload();
                }}
              >
                标为已读
              </a>,
            ]
          : ['-'],
    },
  ];

  return (
    <PageShell
      title="通知中心"
      subTitle="站内消息权限隔离、敏感内容脱敏与飞书机器人业务通知渠道"
      extra={[
        <Badge key="unread" count={summaryQuery.data?.unread_count ?? 0} showZero>
          <Tag color="blue">未读消息</Tag>
        </Badge>,
        <ProjectSelector
          key="ps"
          value={projectId}
          onChange={(id) => {
            setProjectId(id);
            void actionRef.current?.reload();
          }}
        />,
      ]}
    >
      <Tabs
        items={[
          {
            key: 'inbox',
            label: `站内通知 (${summaryQuery.data?.unread_count ?? 0} 未读)`,
            children: (
              <ProTable<NotificationItem>
                key={projectId ?? 'all'}
                rowKey="id"
                actionRef={actionRef}
                columns={notifColumns}
                search={false}
                toolBarRender={() => [
                  <Button
                    key="batch-read"
                    icon={<CheckOutlined />}
                    onClick={async () => {
                      const res = await notificationsApi.batchRead({ project_id: projectId ?? undefined });
                      message.success(`已批量标记 ${res.updated} 条通知为已读`);
                      void summaryQuery.refetch();
                      void actionRef.current?.reload();
                    }}
                  >
                    全部标为已读
                  </Button>,
                ]}
                request={async (params) => {
                  const res = await notificationsApi.list({
                    page: params.current || 1,
                    page_size: params.pageSize || 20,
                    project_id: projectId ?? undefined,
                  });
                  return { data: res.items, total: res.total, success: true };
                }}
              />
            ),
          },
          {
            key: 'channels',
            label: '飞书机器人渠道',
            children: !projectId ? (
              <EmptyView description="请先选择项目以管理飞书机器人通知渠道" />
            ) : (
              <>
                <div style={{ marginBottom: 12 }}>
                  <ModalForm
                    title="新增飞书机器人通知渠道"
                    trigger={<Button type="primary" icon={<PlusOutlined />}>新增飞书渠道</Button>}
                    modalProps={{ destroyOnClose: true }}
                    onFinish={async (v) => {
                      try {
                        await notificationsApi.createChannel(projectId, {
                          name: v.name as string,
                          webhook_url: v.webhook_url as string,
                          signing_secret: (v.signing_secret as string) || undefined,
                          subscribed_events: (v.subscribed_events as string[]) || ['defect_status_changed'],
                        });
                        message.success('飞书渠道已创建');
                        void channelsQuery.refetch();
                        return true;
                      } catch (err) {
                        message.error(getErrorMessage(err));
                        return false;
                      }
                    }}
                  >
                    <ProFormText name="name" label="渠道名称" rules={[{ required: true }]} />
                    <ProFormText name="webhook_url" label="飞书 Webhook URL（加密存储）" rules={[{ required: true }]} />
                    <ProFormText.Password name="signing_secret" label="加签密钥（可选）" />
                    <ProFormCheckbox.Group
                      name="subscribed_events"
                      label="订阅事件"
                      initialValue={['job_failed', 'test_plan_run', 'defect_status_changed', 'defect_shared']}
                      options={EVENT_OPTIONS}
                    />
                  </ModalForm>
                </div>
                <Table<NotificationChannelItem>
                  rowKey="id"
                  dataSource={channelsQuery.data || []}
                  pagination={false}
                  columns={[
                    { title: '渠道名称', dataIndex: 'name' },
                    { title: '脱敏地址', dataIndex: 'webhook_url_masked' },
                    {
                      title: '加签',
                      render: (_, r) => (r.has_signing_secret ? <Tag color="green">已启用</Tag> : <Tag>未设置</Tag>),
                    },
                    {
                      title: '订阅事件',
                      render: (_, r) => (
                        <Space wrap>
                          {r.subscribed_events.map((e) => (
                            <Tag key={e}>{e}</Tag>
                          ))}
                        </Space>
                      ),
                    },
                    {
                      title: '操作',
                      render: (_, r) => (
                        <Space>
                          <a
                            onClick={async () => {
                              const res = await notificationsApi.testChannel(projectId, r.id);
                              message.info(`测试发送结果：${res.status}${res.error_message ? `（${res.error_message}）` : ''}`);
                              void deliveriesQuery.refetch();
                            }}
                          >
                            测试发送
                          </a>
                          <Popconfirm
                            title="确认删除该飞书渠道？"
                            onConfirm={async () => {
                              await notificationsApi.deleteChannel(projectId, r.id);
                              message.success('渠道已删除');
                              void channelsQuery.refetch();
                            }}
                          >
                            <a style={{ color: '#ff4d4f' }}>删除</a>
                          </Popconfirm>
                        </Space>
                      ),
                    },
                  ]}
                />
              </>
            ),
          },
          {
            key: 'deliveries',
            label: '投递审计记录',
            children: !projectId ? (
              <EmptyView description="请先选择项目查看飞书通知投递审计" />
            ) : (
              <Table<NotificationDeliveryItem>
                rowKey="id"
                dataSource={deliveriesQuery.data || []}
                pagination={false}
                columns={[
                  { title: '事件', dataIndex: 'event_type', width: 150 },
                  {
                    title: '投递状态',
                    dataIndex: 'status',
                    width: 150,
                    render: (v: string) => (
                      <Tag color={v === 'sent' ? 'green' : v === 'skipped_no_credentials' ? 'orange' : 'red'}>{v}</Tag>
                    ),
                  },
                  { title: '脱敏消息预览', dataIndex: 'payload_preview', ellipsis: true },
                  { title: '错误信息', dataIndex: 'error_message', ellipsis: true },
                  { title: '时间', dataIndex: 'created_at', width: 170, render: (v: string) => dayjs(v).format('YYYY-MM-DD HH:mm:ss') },
                ]}
              />
            ),
          },
        ]}
      />
    </PageShell>
  );
}
