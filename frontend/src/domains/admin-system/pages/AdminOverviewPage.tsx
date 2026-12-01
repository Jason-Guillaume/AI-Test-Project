import { useQuery } from '@tanstack/react-query';
import { Card, List, Statistic } from 'antd';
import { Link } from 'react-router-dom';
import { httpClient } from '@/shared/api/httpClient';
import type { DashboardOverviewOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';
import { formatDateTime } from '@/shared/lib/formatters';

export function AdminOverviewPage() {
  const overview = useQuery({
    queryKey: ['admin', 'overview'],
    queryFn: () => httpClient.get<DashboardOverviewOut>('/dashboard/overview').then((res) => res.data),
  });

  return (
    <div className="atp-page-shell">
      <PageHeader title="管理概览" subtitle="查看平台组织、项目、账号和最近的审计事件。" />
      {overview.isPending && <LoadingState />}
      {overview.isError && <ErrorState error={overview.error} onRetry={overview.refetch} />}
      {overview.data && <>
        <div className="atp-metrics atp-surface">
          <Statistic title="组织" value={overview.data.organization_count} />
          <Statistic title="项目" value={overview.data.project_count} />
          <Statistic title="活跃用户" value={overview.data.active_user_count ?? '—'} />
        </div>
        <Card size="small" title="最近审计事件" extra={<Link to="/admin/audit-logs">查看审计日志</Link>}>
          <List
            dataSource={overview.data.recent_audits}
            locale={{ emptyText: '暂无审计事件' }}
            renderItem={(event) => (
              <List.Item>
                <List.Item.Meta title={event.summary || event.action} description={formatDateTime(event.created_at)} />
              </List.Item>
            )}
          />
        </Card>
      </>}
    </div>
  );
}
