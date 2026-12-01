/**
 * 系统管理后台 - 审计日志页面：支持按动作与关键字检索，并提供完整请求上下文详情抽屉。
 */
import { useQuery } from '@tanstack/react-query';
import { Button, Card, Descriptions, Drawer, Input, Space, Table, Tag } from 'antd';
import { useState } from 'react';
import { adminSystemApi } from '@/domains/admin-system/api/adminSystemApi';
import { queryKeys } from '@/shared/api/queryKeys';
import type { AuditLogOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { formatDateTime, safeJsonStringify } from '@/shared/lib/formatters';

export function AuditLogsPage() {
  const [keyword, setKeyword] = useState('');
  const [action, setAction] = useState('');
  const [activeLog, setActiveLog] = useState<AuditLogOut | null>(null);

  const logsQuery = useQuery({
    queryKey: queryKeys.admin.auditLogs({ keyword, action }),
    queryFn: () =>
      adminSystemApi.listAuditLogs({
        page: 1,
        page_size: 100,
        keyword: keyword || undefined,
        action: action || undefined,
      }),
  });

  return (
    <div className="atp-page-shell">
      <PageHeader title="审计日志" subtitle="全平台关键写操作、权限变更与高风险工具调用的不可篡改审计追踪" />

      <Card size="small">
        <div className="atp-toolbar">
          <Space wrap>
            <Input.Search allowClear placeholder="搜索操作者或摘要" style={{ width: 240 }} onSearch={setKeyword} />
            <Input.Search allowClear placeholder="按动作过滤（如 auth.login）" style={{ width: 220 }} onSearch={setAction} />
          </Space>
          <Tag>共 {logsQuery.data?.total ?? 0} 条记录</Tag>
        </div>

        <Table
          size="small"
          rowKey="id"
          loading={logsQuery.isFetching}
          dataSource={logsQuery.data?.items ?? []}
          columns={[
            { title: '时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
            { title: '操作人', dataIndex: 'actor_username', width: 120 },
            { title: '动作', dataIndex: 'action', width: 170, render: (v: string) => <Tag color="blue">{v}</Tag> },
            { title: '资源类型', dataIndex: 'resource_type', width: 120 },
            { title: '摘要', dataIndex: 'summary', ellipsis: true },
            {
              title: '详情',
              width: 80,
              render: (_, r) => (
                <Button size="small" type="link" onClick={() => setActiveLog(r)}>
                  查看
                </Button>
              ),
            },
          ]}
        />
      </Card>

      <Drawer title="审计事件详情" open={Boolean(activeLog)} onClose={() => setActiveLog(null)} width={600}>
        {activeLog ? (
          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label="Request ID">{activeLog.request_id}</Descriptions.Item>
            <Descriptions.Item label="操作人">{activeLog.actor_username}</Descriptions.Item>
            <Descriptions.Item label="动作">{activeLog.action}</Descriptions.Item>
            <Descriptions.Item label="资源">{`${activeLog.resource_type} #${activeLog.resource_id}`}</Descriptions.Item>
            <Descriptions.Item label="摘要">{activeLog.summary}</Descriptions.Item>
            <Descriptions.Item label="附加明细">
              <pre style={{ margin: 0, fontSize: 12 }}>{safeJsonStringify(activeLog.detail)}</pre>
            </Descriptions.Item>
          </Descriptions>
        ) : null}
      </Drawer>
    </div>
  );
}
