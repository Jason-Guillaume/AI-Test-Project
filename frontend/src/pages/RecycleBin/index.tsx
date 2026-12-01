/**
 * 统一回收站页面：按资源类型筛选、批量恢复（冲突策略）、永久删除审批流与保留期清理策略。
 */
import { DeleteOutlined, RollbackOutlined } from '@ant-design/icons';
import { ModalForm, ProFormText, ProTable, type ActionType, type ProColumns } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Popconfirm, Space, Table, Tabs, Tag } from 'antd';
import dayjs from 'dayjs';
import { useRef, useState } from 'react';
import { getErrorMessage } from '@/api/client';
import {
  recycleBinApi,
  type RecycleBinRecordItem,
  type RecyclePurgeApprovalItem,
} from '@/api/quality';
import { PageShell } from '@/components/PageShell';
import { ProjectSelector } from '@/components/ProjectSelector';
import { EmptyView } from '@/components/StatusView';

export function RecycleBinPage() {
  const { message } = App.useApp();
  const actionRef = useRef<ActionType | undefined>(undefined);
  const [projectId, setProjectId] = useState<number | null>(null);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);

  const approvalsQuery = useQuery({
    queryKey: ['recycle-purge-approvals', projectId],
    queryFn: () => recycleBinApi.listPurgeApprovals(projectId!),
    enabled: projectId !== null,
  });

  const columns: ProColumns<RecycleBinRecordItem>[] = [
    {
      title: '资源类型',
      dataIndex: 'resource_type',
      width: 120,
      valueType: 'select',
      valueEnum: {
        defect: { text: '缺陷' },
        report: { text: '测试报告' },
      },
      render: (v) => <Tag color="purple">{v}</Tag>,
    },
    { title: '资源标识', dataIndex: 'resource_key', width: 140, search: false },
    { title: '资源名称', dataIndex: 'resource_name' },
    { title: '删除人', dataIndex: 'deleted_by_name', width: 110, search: false },
    { title: '来源', dataIndex: 'delete_source', width: 130, search: false },
    { title: '删除原因', dataIndex: 'delete_reason', search: false, ellipsis: true },
    {
      title: '删除时间',
      dataIndex: 'deleted_at',
      width: 170,
      search: false,
      render: (_, r) => dayjs(r.deleted_at).format('YYYY-MM-DD HH:mm:ss'),
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 110,
      search: false,
      render: (v) => <Tag color={v === 'deleted' ? 'orange' : 'blue'}>{v}</Tag>,
    },
    {
      title: '操作',
      valueType: 'option',
      width: 160,
      render: (_, r) => [
        <a
          key="restore"
          onClick={async () => {
            if (!projectId) return;
            try {
              const res = await recycleBinApi.batchRestore(projectId, [r.id], 'rename');
              message.success(`恢复完成：成功 ${res.restored_count} 项，冲突 ${res.conflict_count} 项`);
              void actionRef.current?.reload();
            } catch (err) {
              message.error(getErrorMessage(err));
            }
          }}
        >
          恢复
        </a>,
        <ModalForm
          key="purge"
          title={`申请永久删除：${r.resource_key || r.resource_name}`}
          trigger={<a style={{ color: '#ff4d4f' }}>申请永久删除</a>}
          modalProps={{ destroyOnClose: true }}
          onFinish={async (v) => {
            if (!projectId) return false;
            try {
              await recycleBinApi.requestPurge(projectId, r.id, v.reason as string);
              message.success('已提交永久删除审批申请');
              void actionRef.current?.reload();
              void approvalsQuery.refetch();
              return true;
            } catch (err) {
              message.error(getErrorMessage(err));
              return false;
            }
          }}
        >
          <ProFormText name="reason" label="删除原因" rules={[{ required: true, min: 2 }]} />
        </ModalForm>,
      ],
    },
  ];

  return (
    <PageShell
      title="统一回收站"
      subTitle="基于软删除注册契约的资源恢复、永久删除审批与保留期清理"
      extra={[
        <ProjectSelector
          key="ps"
          value={projectId}
          onChange={(id) => {
            setProjectId(id);
            setSelectedIds([]);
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
              key: 'records',
              label: '已删除资源',
              children: (
                <ProTable<RecycleBinRecordItem>
                  key={projectId}
                  rowKey="id"
                  actionRef={actionRef}
                  columns={columns}
                  rowSelection={{
                    selectedRowKeys: selectedIds,
                    onChange: (keys) => setSelectedIds(keys as number[]),
                  }}
                  toolBarRender={() => [
                    <Button
                      key="batch-restore"
                      type="primary"
                      icon={<RollbackOutlined />}
                      disabled={selectedIds.length === 0}
                      onClick={async () => {
                        try {
                          const res = await recycleBinApi.batchRestore(projectId, selectedIds, 'rename');
                          message.success(`已恢复 ${res.restored_count} 项，冲突 ${res.conflict_count} 项`);
                          setSelectedIds([]);
                          void actionRef.current?.reload();
                        } catch (err) {
                          message.error(getErrorMessage(err));
                        }
                      }}
                    >
                      批量恢复 ({selectedIds.length})
                    </Button>,
                    <Popconfirm
                      key="cleanup"
                      title="确认按 30 天保留策略清理过期回收站资源？"
                      onConfirm={async () => {
                        try {
                          const res = await recycleBinApi.cleanup(projectId, 30, false);
                          message.success(`已清理 ${res.purged_count} 项，跳过阻塞 ${res.skipped_blocked_count} 项`);
                          void actionRef.current?.reload();
                        } catch (err) {
                          message.error(getErrorMessage(err));
                        }
                      }}
                    >
                      <Button icon={<DeleteOutlined />}>执行过期清理</Button>
                    </Popconfirm>,
                  ]}
                  request={async (params) => {
                    const res = await recycleBinApi.list(projectId, {
                      page: params.current || 1,
                      page_size: params.pageSize || 20,
                      resource_type: params.resource_type as string | undefined,
                      keyword: params.resource_name as string | undefined,
                    });
                    return { data: res.items, total: res.total, success: true };
                  }}
                />
              ),
            },
            {
              key: 'approvals',
              label: '永久删除审批',
              children: (
                <Table<RecyclePurgeApprovalItem>
                  rowKey="id"
                  dataSource={approvalsQuery.data || []}
                  pagination={false}
                  columns={[
                    { title: '审批单号', dataIndex: 'id', width: 90 },
                    { title: '回收记录 ID', dataIndex: 'record_id', width: 110 },
                    { title: '申请人', dataIndex: 'requested_by_name', width: 120 },
                    { title: '申请原因', dataIndex: 'request_reason' },
                    {
                      title: '状态',
                      dataIndex: 'status',
                      width: 100,
                      render: (v: string) => (
                        <Tag color={v === 'pending' ? 'orange' : v === 'approved' ? 'green' : 'red'}>{v}</Tag>
                      ),
                    },
                    { title: '审批人', dataIndex: 'reviewed_by_name', width: 120 },
                    {
                      title: '操作',
                      width: 150,
                      render: (_, r) =>
                        r.status === 'pending' ? (
                          <Space>
                            <Popconfirm
                              title="批准永久删除将物理清除该资源且不可恢复，确认？"
                              onConfirm={async () => {
                                try {
                                  await recycleBinApi.reviewPurgeApproval(projectId, r.id, true, '审批通过');
                                  message.success('已批准永久删除');
                                  void approvalsQuery.refetch();
                                  void actionRef.current?.reload();
                                } catch (err) {
                                  message.error(getErrorMessage(err));
                                }
                              }}
                            >
                              <a style={{ color: '#ff4d4f' }}>批准</a>
                            </Popconfirm>
                            <a
                              onClick={async () => {
                                await recycleBinApi.reviewPurgeApproval(projectId, r.id, false, '驳回');
                                message.success('已驳回申请');
                                void approvalsQuery.refetch();
                                void actionRef.current?.reload();
                              }}
                            >
                              驳回
                            </a>
                          </Space>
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
