/**
 * 缺陷管理主页面：列表筛选、状态流转、批量删除、Excel 导出、公开分享批次创建与详情抽屉。
 */
import { CopyOutlined, DownloadOutlined, PlusOutlined, ShareAltOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, Modal, Popconfirm, Select, Space, Table, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { DefectDetailDrawer } from '@/domains/defects/components/DefectDetailDrawer';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { DefectOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function DefectsPage() {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [keyword, setKeyword] = useState('');
  const [statusFilter, setStatusFilter] = useState<string | undefined>(undefined);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [activeDefect, setActiveDefect] = useState<DefectOut | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [form] = Form.useForm();

  const listQuery = useQuery({
    queryKey: queryKeys.defects.list(projectId ?? 0, { keyword, status: statusFilter }),
    queryFn: () =>
      defectsApi.list(projectId!, {
        page: 1,
        page_size: 100,
        keyword: keyword || undefined,
        status: statusFilter,
      }),
    enabled: Boolean(projectId),
  });

  const sharesQuery = useQuery({
    queryKey: queryKeys.defects.shares(projectId ?? 0),
    queryFn: () => defectsApi.listShares(projectId!),
    enabled: Boolean(projectId),
  });

  const createMutation = useMutation({
    mutationFn: (v: {
      title: string;
      severity: 'critical' | 'high' | 'medium' | 'low';
      priority: 'P0' | 'P1' | 'P2' | 'P3';
      category?: 'functional' | 'api' | 'ui' | 'security' | 'performance';
      reproduction_steps?: string;
    }) =>
      defectsApi.create(projectId!, {
        title: v.title,
        module_name: '',
        severity: v.severity,
        priority: v.priority,
        category: v.category ?? 'functional',
        reproduction_steps: v.reproduction_steps ?? '',
        actual_result: '',
        expected_result: '',
      }),
    onSuccess: () => {
      message.success('缺陷已提交');
      setCreateOpen(false);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const batchDeleteMutation = useMutation({
    mutationFn: () => defectsApi.batchDelete(projectId!, selectedIds),
    onSuccess: () => {
      message.success(`已将 ${selectedIds.length} 条缺陷移入回收站`);
      setSelectedIds([]);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const shareMutation = useMutation({
    mutationFn: () =>
      defectsApi.createShare(projectId!, {
        title: `缺陷协作分享 (${selectedIds.length} 条)`,
        defect_ids: selectedIds,
        expires_hours: 72,
        require_review_before_writeback: true,
      }),
    onSuccess: (batch) => {
      const shareUrl = `${window.location.origin}/share/defects/${batch.share_token}`;
      void navigator.clipboard.writeText(shareUrl).catch(() => undefined);
      message.success('公开分享链接已创建并尝试复制到剪贴板');
      setSelectedIds([]);
      void queryClient.invalidateQueries({ queryKey: queryKeys.defects.shares(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const handleExport = async () => {
    try {
      const blob = await defectsApi.exportExcel(projectId!);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `defects-project-${projectId}.xlsx`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      message.error(getErrorMessage(e, '导出失败'));
    }
  };

  if (!projectId) return <ProjectRequiredState onGoProjects={() => navigate('/workspace/projects')} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="缺陷管理"
        subtitle="缺陷登记、状态流转、协作评论、批量操作、Excel 导出与外部开发只读分享闭环"
        extra={
          <Space>
            <Button icon={<DownloadOutlined />} onClick={() => void handleExport()}>
              导出 Excel
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
              新建缺陷
            </Button>
          </Space>
        }
      />

      <Card size="small">
        <Tabs
          items={[
            {
              key: 'list',
              label: `缺陷列表 (${listQuery.data?.total ?? 0})`,
              children: (
                <>
                  <div className="atp-toolbar">
                    <Space wrap>
                      <Input.Search allowClear placeholder="搜索缺陷编号或标题" style={{ width: 240 }} onSearch={setKeyword} />
                      <Select
                        allowClear
                        placeholder="状态筛选"
                        style={{ width: 130 }}
                        value={statusFilter}
                        onChange={setStatusFilter}
                        options={[
                          { value: 'open', label: '待确认' },
                          { value: 'in_progress', label: '处理中' },
                          { value: 'fixed', label: '已修复' },
                          { value: 'verified', label: '已验证' },
                          { value: 'closed', label: '已关闭' },
                        ]}
                      />
                    </Space>
                    {selectedIds.length > 0 ? (
                      <Space>
                        <Tag color="blue">已选 {selectedIds.length} 条</Tag>
                        <Button
                          size="small"
                          icon={<ShareAltOutlined />}
                          loading={shareMutation.isPending}
                          onClick={() => shareMutation.mutate()}
                        >
                          生成分享链接
                        </Button>
                        <Popconfirm title="确认将选中缺陷移入回收站？" onConfirm={() => batchDeleteMutation.mutate()}>
                          <Button size="small" danger loading={batchDeleteMutation.isPending}>
                            批量删除
                          </Button>
                        </Popconfirm>
                      </Space>
                    ) : null}
                  </div>
                  <Table
                    size="small"
                    rowKey="id"
                    loading={listQuery.isFetching}
                    dataSource={listQuery.data?.items ?? []}
                    rowSelection={{
                      selectedRowKeys: selectedIds,
                      onChange: (keys) => setSelectedIds(keys as number[]),
                    }}
                    columns={[
                      { title: '编号', dataIndex: 'defect_key', width: 115, render: (v: string) => <Tag>{v}</Tag> },
                      { title: '缺陷标题', dataIndex: 'title', ellipsis: true },
                      { title: '严重度', dataIndex: 'severity', width: 85, render: (v: string) => <StatusTag value={v} /> },
                      { title: '优先级', dataIndex: 'priority', width: 75, render: (v: string) => <StatusTag value={v} /> },
                      { title: '状态', dataIndex: 'status', width: 95, render: (v: string) => <StatusTag value={v} /> },
                      { title: '创建时间', dataIndex: 'created_at', width: 160, render: (v: string) => formatDateTime(v) },
                      {
                        title: '操作',
                        width: 90,
                        render: (_, r) => (
                          <Button size="small" type="link" onClick={() => setActiveDefect(r)}>
                            详情
                          </Button>
                        ),
                      },
                    ]}
                  />
                </>
              ),
            },
            {
              key: 'shares',
              label: `公开分享批次 (${sharesQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={sharesQuery.isFetching}
                  dataSource={sharesQuery.data ?? []}
                  columns={[
                    { title: '分享标题', dataIndex: 'title' },
                    { title: '过期时间', dataIndex: 'expires_at', width: 165, render: (v: string) => formatDateTime(v) },
                    {
                      title: '状态',
                      width: 90,
                      render: (_, r) => (r.revoked_at ? <Tag color="default">已撤销</Tag> : <Tag color="success">有效</Tag>),
                    },
                    {
                      title: '操作',
                      width: 180,
                      render: (_, r) => (
                        <Space>
                          <Button
                            size="small"
                            type="link"
                            icon={<CopyOutlined />}
                            onClick={() => {
                              const url = `${window.location.origin}/share/defects/${r.share_token}`;
                              void navigator.clipboard.writeText(url);
                              message.success('分享链接已复制');
                            }}
                          >
                            复制链接
                          </Button>
                          {!r.revoked_at ? (
                            <Button
                              size="small"
                              type="link"
                              danger
                              onClick={() =>
                                void defectsApi.revokeShare(projectId, r.id).then(() => {
                                  message.success('已撤销分享');
                                  void queryClient.invalidateQueries({ queryKey: queryKeys.defects.shares(projectId) });
                                })
                              }
                            >
                              撤销
                            </Button>
                          ) : null}
                        </Space>
                      ),
                    },
                  ]}
                />
              ),
            },
          ]}
        />
      </Card>

      <Modal
        title="新建缺陷"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={createMutation.isPending}
        destroyOnClose
      >
        <Form form={form} layout="vertical" onFinish={(v) => createMutation.mutate(v)}>
          <Form.Item name="title" label="缺陷标题" rules={[{ required: true, message: '请输入缺陷标题' }]}>
            <Input placeholder="简要描述问题现象" />
          </Form.Item>
          <Space size={12}>
            <Form.Item name="severity" label="严重程度" initialValue="medium" style={{ width: 150 }}>
              <Select options={[{ value: 'critical', label: '致命' }, { value: 'high', label: '高' }, { value: 'medium', label: '中' }, { value: 'low', label: '低' }]} />
            </Form.Item>
            <Form.Item name="priority" label="优先级" initialValue="P1" style={{ width: 120 }}>
              <Select options={['P0', 'P1', 'P2', 'P3'].map((v) => ({ value: v, label: v }))} />
            </Form.Item>
            <Form.Item name="category" label="缺陷归类" initialValue="functional" style={{ width: 150 }}>
              <Select
                options={[
                  { value: 'functional', label: '功能' },
                  { value: 'api', label: '接口' },
                  { value: 'ui', label: 'UI' },
                  { value: 'security', label: '安全' },
                  { value: 'performance', label: '性能' },
                ]}
              />
            </Form.Item>
          </Space>
          <Form.Item name="reproduction_steps" label="复现步骤">
            <Input.TextArea rows={4} placeholder="1. 前置条件&#10;2. 操作步骤&#10;3. 实际现象与预期对比" />
          </Form.Item>
        </Form>
      </Modal>

      <DefectDetailDrawer projectId={projectId} defect={activeDefect} onClose={() => setActiveDefect(null)} />
    </div>
  );
}
