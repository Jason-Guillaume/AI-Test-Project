/**
 * 缺陷管理页面：缺陷全生命周期 + 飞书受控分享批次管理（高强度可撤销/可过期链接）。
 */
import { PlusOutlined, ShareAltOutlined } from '@ant-design/icons';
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
import { App, Button, Popconfirm, Table, Tabs, Tag, Typography } from 'antd';
import dayjs from 'dayjs';
import { useRef, useState } from 'react';
import { getErrorMessage } from '@/api/client';
import { defectsApi, type DefectItem, type DefectShareBatch } from '@/api/testing';
import { PageShell } from '@/components/PageShell';
import { ProjectSelector } from '@/components/ProjectSelector';
import { EmptyView } from '@/components/StatusView';

export function DefectsPage() {
  const { message } = App.useApp();
  const actionRef = useRef<ActionType | undefined>(undefined);
  const [projectId, setProjectId] = useState<number | null>(null);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);

  const sharesQuery = useQuery({
    queryKey: ['defect-shares', projectId],
    queryFn: () => defectsApi.listShares(projectId!),
    enabled: projectId !== null,
  });

  const columns: ProColumns<DefectItem>[] = [
    { title: '编号', dataIndex: 'defect_key', width: 130, search: false, render: (v) => <Tag color="purple">{v}</Tag> },
    { title: '缺陷标题', dataIndex: 'title' },
    { title: '严重程度', dataIndex: 'severity', width: 100, search: false, render: (v) => <Tag color={v === 'critical' || v === 'high' ? 'red' : 'orange'}>{v}</Tag> },
    { title: '优先级', dataIndex: 'priority', width: 80, search: false },
    { title: '状态', dataIndex: 'status', width: 100, search: false, render: (v) => <Tag color="blue">{v}</Tag> },
    {
      title: '操作',
      valueType: 'option',
      width: 140,
      render: (_, row) => [
        <a
          key="fix"
          onClick={async () => {
            if (!projectId) return;
            await defectsApi.updateStatus(projectId, row.id, '已修复');
            message.success('状态已更新为已修复');
            void actionRef.current?.reload();
          }}
        >
          标记已修复
        </a>,
      ],
    },
  ];

  return (
    <PageShell
      title="缺陷管理"
      subTitle="缺陷全生命周期跟踪与飞书受控匿名分享回写"
      extra={[<ProjectSelector key="ps" value={projectId} onChange={(id) => { setProjectId(id); setSelectedIds([]); void actionRef.current?.reload(); }} />]}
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
                    <ModalForm
                      key="share"
                      title="生成飞书受控分享批次"
                      trigger={
                        <Button icon={<ShareAltOutlined />} disabled={selectedIds.length === 0}>
                          分享所选 ({selectedIds.length})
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
    </PageShell>
  );
}
