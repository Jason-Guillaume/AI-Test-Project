/**
 * 报告公开只读分享页（/share/reports/:token）。
 */
import { useQuery } from '@tanstack/react-query';
import { Card, Typography } from 'antd';
import { useParams } from 'react-router-dom';
import { reportsApi } from '@/domains/reports/api/reportsApi';
import { queryKeys } from '@/shared/api/queryKeys';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';
import { safeJsonStringify } from '@/shared/lib/formatters';

export function PublicReportSharePage() {
  const { token = '' } = useParams();
  const reportQuery = useQuery({
    queryKey: queryKeys.reports.publicReport(token),
    queryFn: () => reportsApi.getPublicReport(token),
    enabled: Boolean(token),
  });

  if (reportQuery.isPending) return <LoadingState tip="正在加载公开报告..." fullHeight />;
  if (reportQuery.isError) return <ErrorState error={reportQuery.error} title="报告分享链接无效或已过期" />;

  return (
    <div style={{ maxWidth: 960, margin: '24px auto', padding: '0 16px' }}>
      <Card>
        <Typography.Title level={4}>测试报告公开分享</Typography.Title>
        <pre style={{ background: '#f8fafc', padding: 14, borderRadius: 6, overflow: 'auto', fontSize: 12.5 }}>
          {safeJsonStringify(reportQuery.data)}
        </pre>
      </Card>
    </div>
  );
}
