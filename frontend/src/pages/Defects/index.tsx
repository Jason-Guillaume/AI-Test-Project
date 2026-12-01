/**
 * 缺陷管理页面：缺陷全生命周期状态机、详情评论附件、批量修改/删除、导入导出、统计趋势与飞书受控分享。
 */
import { DeleteOutlined, PlusOutlined, ShareAltOutlined, UploadOutlined } from '@ant-design/icons';
import {
  ModalForm,
  ProFormSelect,
  ProFormText,
  ProFormTextArea,
  ProTable,
  type ActionType,
  type ProColumns,
} from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import {
  App,
  Button,
  Card,
  Col,
  Descriptions,
  Drawer,
  Input,
  List,
  Popconfirm,
  Row,
  Space,
  Statistic,
  Table,
  Tabs,
  Tag,
  Typography,
  Upload,
} from 'antd';
import dayjs from 'dayjs';
import { useRef, useState } from 'react';
import { getErrorMessage } from '@/api/client';
import { defectsApi, type DefectItem, type DefectShareBatch } from '@/api/p2p3';
import { qualityDefectsApi } from '@/api/quality';
import { PageShell } from '@/components/PageShell';
import { ProjectSelector } from '@/components/ProjectSelector';
import { EmptyView } from '@/components/StatusView';

const WORKFLOW_ACTIONS = [
  { key: 'confirm', label: '确认' },
  { key: 'start', label: '处理中' },
  { key: 'fix', label: '已修复' },
  { key: 'retest', label: '待复测' },
  { key: 'close', label: '关闭' },
  { key: 'reopen', label: '重新打开' },
];

export function DefectsPage() {
  const { message } = App.useApp();
  const actionRef = useRef<ActionType | undefined>(undefined);
  const [projectId, setProjectId] = useState<number | null>(null);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [detailId, setDetailId] = useState<number | null>(null);
  const [commentText, setCommentText] = useState('');

  const sharesQuery = useQuery({
    queryKey: ['defect-shares', projectId],
    queryFn: () => defectsApi.listShares(projectId!),
    enabled: projectId !== null,
  });

  const analyticsQuery = useQuery({
    queryKey: ['defect-analytics', projectId],
    queryFn: () => qualityDefectsApi.analytics(projectId!, 14),
    enabled: projectId !== null,
  });

  const detailQuery = useQuery({
    queryKey: ['defect-detail', projectId, detailId],
    queryFn: () => qualityDefectsApi.get(projectId!, detailId!),
    enabled: projectId !== null && detailId !== null,
  });

  const commentsQuery = useQuery({
    queryKey: ['defect-comments', projectId, detailId],
    queryFn: () => qualityDefectsApi.listComments(projectId!, detailId!),
    enabled: projectId !== null && detailId !== null,
  });

  const attachmentsQuery = useQuery({
    queryKey: ['defect-attachments', projectId, detailId],
    queryFn: () => qualityDefectsApi.listAttachments(projectId!, detailId!),
    enabled: projectId !== null && detailId !== null,
  });

  const columns: ProColumns<DefectItem>[] = [
    { title: '编号', dataIndex: 'defect_key', width: 130, search: false, render: (v) => <Tag color="purple">{v}</Tag> },
    {
      title: '缺陷标题',
      dataIndex: 'title',
      render: (_, row) => <a onClick={() => setDetailId(row.id)}>{row.title}</a>,
    },
    { title: '严重程度', dataIndex: 'severity', width: 100, search: false, render: (v) => <Tag color={v === 'critical' || v === 'high' ? 'red' : 'orange'}>{v}</Tag> },
    { title: '优先级', dataIndex: 'priority', width: 80, search: false },
    { title: '状态', dataIndex: 'status', width: 100, search: false, render: (v) => <Tag color="blue">{v}</Tag> },
    {
      title: '操作',
      valueType: 'option',
      width: 140,
      render: (_, row) => [
        <a key="detail" onClick={() => setDetailId(row.id)}>
          详情/流转
        </a>,
      ],
    },
  ];

  return (
    <PageShell
      title="缺陷管理"
      subTitle="服务端状态机流转、附件与变更历史、批量导入导出、趋势统计与飞书受控分享"
      extra={[
        <ProjectSelector
          key="ps"
          value={projectId}
          onChange={(id) => {
            setProjectId(id);
            setSelectedIds([]);
            setDetailId(null);
            void actionRef.current?.reload();
          }}
        />,
      ]}
    >
      {!projectId ? (
        <EmptyView description="请先选择项目" />
      ) : (
        <Tabs
          items={[
            {
              key: 'list',
              label: '缺陷列表',
              children: (
                <ProTable<DefectItem>
                  key={projectId}
                  rowKey="id"
                  actionRef={actionRef}
                  columns={columns}
                  rowSelection={{
                    selectedRowKeys: selectedIds,
                    onChange: (keys) => setSelectedIds(keys as number[]),
                  }}
                  request={async (params) => {
                    const res = await defectsApi.list(projectId, {
                      page: params.current || 1,
                      page_size: params.pageSize || 20,
                      keyword: params.title as string | undefined,
                    });
                    return { data: res.items, total: res.total, success: true };
                  }}
                  toolBarRender={() => [
                    <Upload
                      key="import"
                      showUploadList={false}
                      accept=".csv,.xlsx"
                      beforeUpload={async (file) => {
                        try {
                          const res = await qualityDefectsApi.importFile(projectId, file);
                          message.success(`导入完成：成功 ${res.created_count} 条，失败 ${res.failed_count} 条`);
                          void actionRef.current?.reload();
                          void analyticsQuery.refetch();
                        } catch (err) {
                          message.error(getErrorMessage(err));
                        }
                        return false;
                      }}
                    >
                      <Button icon={<UploadOutlined />}>批量导入</Button>
                    </Upload>,
                    <Popconfirm
                      key="batch-delete"
                      title={`确认将所选 ${selectedIds.length} 条缺陷移入统一回收站？`}
                      onConfirm={async () => {
                        try {
                          const res = await qualityDefectsApi.batchDelete(projectId, selectedIds, '列表批量删除');
                          message.success(`已移入回收站 ${res.affected} 条缺陷`);
                          setSelectedIds([]);
                          void actionRef.current?.reload();
                          void analyticsQuery.refetch();
                        } catch (err) {
                          message.error(getErrorMessage(err));
                        }
                      }}
                    >
                      <Button danger icon={<DeleteOutlined />} disabled={selectedIds.length === 0}>
                        批量删除 ({selectedIds.length})
                      </Button>
                    </Popconfirm>,
                    <ModalForm
                      key="share"
                      title="生成飞书受控分享批次"
                      trigger={
                        <Button icon={<ShareAltOutlined />} disabled={selectedIds.length === 0}>
                          飞书分享 ({selectedIds.length})
                        </Button>
                      }
                      modalProps={{ destroyOnClose: true }}
                      onFinish={async (v) => {
                        try {
                          const batch = await defectsApi.createShare(projectId, {
                            title: v.title as string,
                            defect_ids: selectedIds,
                            expires_hours: 72,
                          });
                          message.success(`分享链接已生成：/share/defects/${batch.share_token}`);
                          void sharesQuery.refetch();
                          return true;
                        } catch (err) {
                          message.error(getErrorMessage(err));
                          return false;
                        }
                      }}
                    >
                      <ProFormText name="title" label="分享批次标题" rules={[{ required: true }]} />
                    </ModalForm>,
                    <ModalForm
                      key="create"
                      title="新建缺陷"
                      trigger={<Button type="primary" icon={<PlusOutlined />}>新建缺陷</Button>}
                      modalProps={{ destroyOnClose: true }}
                      onFinish={async (v) => {
                        try {
                          await defectsApi.create(projectId, {
                            title: v.title as string,
                            severity: v.severity as string,
                            priority: v.priority as string,
                            reproduction_steps: (v.reproduction_steps as string) || '',
                          });
                          message.success('缺陷已创建');
                          void actionRef.current?.reload();
                          void analyticsQuery.refetch();
                          return true;
                        } catch (err) {
                          message.error(getErrorMessage(err));
                          return false;
                        }
                      }}
                    >
                      <ProFormText name="title" label="缺陷标题" rules={[{ required: true }]} />
                      <ProFormSelect
                        name="severity"
                        label="严重程度"
                        initialValue="medium"
                        options={['critical', 'high', 'medium', 'low'].map((s) => ({ label: s, value: s }))}
                      />
                      <ProFormSelect
                        name="priority"
                        label="优先级"
                        initialValue="P2"
                        options={['P0', 'P1', 'P2', 'P3'].map((p) => ({ label: p, value: p }))}
                      />
                      <ProFormTextArea name="reproduction_steps" label="复现步骤" />
                    </ModalForm>,
                  ]}
                />
              ),
            },
            {
              key: 'analytics',
              label: '统计与趋势',
              children: analyticsQuery.data ? (
                <Space direction="vertical" style={{ width: '100%' }} size="middle">
                  <Row gutter={16}>
                    <Col span={6}><Card><Statistic title="缺陷总数" value={analyticsQuery.data.total_count} /></Card></Col>
                    <Col span={6}><Card><Statistic title="未关闭" value={analyticsQuery.data.open_count} /></Card></Col>
                    <Col span={6}><Card><Statistic title="待复测/已修复" value={analyticsQuery.data.resolved_count} /></Card></Col>
                    <Col span={6}><Card><Statistic title="已关闭/已拒绝" value={analyticsQuery.data.closed_count} /></Card></Col>
                  </Row>
                  <Card title="近 14 天缺陷趋势">
                    <Table
                      rowKey="date"
                      size="small"
                      pagination={false}
                      dataSource={analyticsQuery.data.trend}
                      columns={[
                        { title: '日期', dataIndex: 'date' },
                        { title: '新建数', dataIndex: 'created_count' },
                        { title: '修复/待复测数', dataIndex: 'resolved_count' },
                        { title: '关闭数', dataIndex: 'closed_count' },
                      ]}
                    />
                  </Card>
                </Space>
              ) : null,
            },
            {
              key: 'shares',
              label: '飞书分享批次',
              children: (
                <Table<DefectShareBatch>
                  rowKey="id"
                  dataSource={sharesQuery.data || []}
                  pagination={false}
                  columns={[
                    { title: '批次标题', dataIndex: 'title' },
                    {
                      title: '分享链接',
                      render: (_, b) => (
                        <Typography.Text copyable>{`${window.location.origin}/share/defects/${b.share_token}`}</Typography.Text>
                      ),
                    },
                    { title: '过期时间', dataIndex: 'expires_at', render: (v: string) => dayjs(v).format('YYYY-MM-DD HH:mm') },
                    {
                      title: '状态',
                      render: (_, b) => (b.revoked_at ? <Tag color="red">已撤销</Tag> : <Tag color="green">有效</Tag>),
                    },
                    {
                      title: '操作',
                      width: 100,
                      render: (_, b) =>
                        !b.revoked_at ? (
                          <Popconfirm
                            title="确认撤销该分享链接？"
                            onConfirm={async () => {
                              await defectsApi.revokeShare(projectId, b.id);
                              message.success('分享链接已撤销');
                              void sharesQuery.refetch();
                            }}
                          >
                            <a style={{ color: '#ff4d4f' }}>撤销</a>
                          </Popconfirm>
                        ) : (
                          '-'
                        ),
                    },
                  ]}
                />
              ),
            },
          ]}
        />
      )}

      <Drawer
        title={detailQuery.data ? `${detailQuery.data.defect_key} - ${detailQuery.data.title}` : '缺陷详情'}
        open={detailId !== null}
        width={680}
        onClose={() => setDetailId(null)}
      >
        {detailQuery.data ? (
          <Space direction="vertical" style={{ width: '100%' }} size="middle">
            <Descriptions bordered size="small" column={2}>
              <Descriptions.Item label="状态"><Tag color="blue">{detailQuery.data.status}</Tag></Descriptions.Item>
              <Descriptions.Item label="严重程度">{detailQuery.data.severity}</Descriptions.Item>
              <Descriptions.Item label="优先级">{detailQuery.data.priority}</Descriptions.Item>
              <Descriptions.Item label="类型">{detailQuery.data.category}</Descriptions.Item>
              <Descriptions.Item label="复现步骤" span={2}>{detailQuery.data.reproduction_steps || '未填写'}</Descriptions.Item>
              <Descriptions.Item label="实际结果" span={2}>{detailQuery.data.actual_result || '未填写'}</Descriptions.Item>
              <Descriptions.Item label="预期结果" span={2}>{detailQuery.data.expected_result || '未填写'}</Descriptions.Item>
            </Descriptions>

            <Card size="small" title="状态机受控流转（服务端强制校验）">
              <Space wrap>
                {WORKFLOW_ACTIONS.map((act) => (
                  <Button
                    key={act.key}
                    size="small"
                    onClick={async () => {
                      try {
                        await qualityDefectsApi.transition(projectId!, detailId!, { action: act.key });
                        message.success(`已执行动作：${act.label}`);
                        void detailQuery.refetch();
                        void commentsQuery.refetch();
                        void actionRef.current?.reload();
                        void analyticsQuery.refetch();
                      } catch (err) {
                        message.error(getErrorMessage(err));
                      }
                    }}
                  >
                    {act.label}
                  </Button>
                ))}
              </Space>
            </Card>

            <Card
              size="small"
              title="附件与截图（默认内部附件不对外公开）"
              extra={
                <Upload
                  showUploadList={false}
                  beforeUpload={async (file) => {
                    try {
                      await qualityDefectsApi.uploadAttachment(projectId!, detailId!, file, true);
                      message.success('附件已上传');
                      void attachmentsQuery.refetch();
                      void commentsQuery.refetch();
                    } catch (err) {
                      message.error(getErrorMessage(err));
                    }
                    return false;
                  }}
                >
                  <Button size="small" icon={<UploadOutlined />}>上传附件</Button>
                </Upload>
              }
            >
              <List
                size="small"
                dataSource={attachmentsQuery.data || []}
                renderItem={(att) => (
                  <List.Item>
                    <Space>
                      <span>{att.file_name}</span>
                      {att.is_screenshot ? <Tag color="cyan">截图</Tag> : null}
                      <Tag>{att.is_internal ? '内部' : '可分享'}</Tag>
                    </Space>
                  </List.Item>
                )}
              />
            </Card>

            <Card size="small" title="评论与变更历史">
              <Space.Compact style={{ width: '100%', marginBottom: 12 }}>
                <Input
                  value={commentText}
                  onChange={(e) => setCommentText(e.target.value)}
                  placeholder="输入评论内容..."
                />
                <Button
                  type="primary"
                  onClick={async () => {
                    if (!commentText.trim()) return;
                    await qualityDefectsApi.addComment(projectId!, detailId!, commentText.trim());
                    setCommentText('');
                    void commentsQuery.refetch();
                  }}
                >
                  发布评论
                </Button>
              </Space.Compact>
              <List
                size="small"
                dataSource={commentsQuery.data || []}
                renderItem={(c) => (
                  <List.Item>
                    <List.Item.Meta
                      title={
                        <Space>
                          <span>{c.author_name}</span>
                          <Tag>{c.event_type}</Tag>
                          <Typography.Text type="secondary">{dayjs(c.created_at).format('YYYY-MM-DD HH:mm')}</Typography.Text>
                        </Space>
                      }
                      description={c.content}
                    />
                  </List.Item>
                )}
              />
            </Card>
          </Space>
        ) : null}
      </Drawer>
    </PageShell>
  );
}
