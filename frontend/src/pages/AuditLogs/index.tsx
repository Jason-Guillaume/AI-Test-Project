/**
 * 操作审计日志页面：基于 ProTable 实现分页、动作筛选与关键词搜索。
 */
import { ProTable, type ProColumns } from '@ant-design/pro-components';
import { Tag } from 'antd';
import dayjs from 'dayjs';
import { auditsApi, type AuditLogOut } from '@/api/endpoints';
import { PageShell } from '@/components/PageShell';

export function AuditLogsPage() {
  const columns: ProColumns<AuditLogOut>[] = [
    { title: '操作人', dataIndex: 'actor_username', width: 130, search: false },
    {
      title: '动作',
      dataIndex: 'action',
      width: 210,
      render: (v) => <Tag color="geekblue">{v}</Tag>,
    },
    { title: '资源类型', dataIndex: 'resource_type', width: 140, search: false },
    { title: '摘要 / 搜索', dataIndex: 'summary' },
    { title: 'Request ID', dataIndex: 'request_id', width: 180, search: false, ellipsis: true },
    {
      title: '时间',
      dataIndex: 'created_at',
      width: 180,
      search: false,
      render: (_, row) => dayjs(row.created_at).format('YYYY-MM-DD HH:mm:ss'),
    },
  ];

  return (
    <PageShell title="操作审计" subTitle="记录认证、组织、项目、环境与凭据的关键变更轨迹">
      <ProTable<AuditLogOut>
        rowKey="id"
        columns={columns}
        search={{ labelWidth: 'auto' }}
        request={async (params) => {
          const res = await auditsApi.list({
            page: params.current || 1,
            page_size: params.pageSize || 20,
            action: params.action as string | undefined,
            keyword: params.summary as string | undefined,
          });
          return { data: res.items, total: res.total, success: true };
        }}
      />
    </PageShell>
  );
}
