import { useQuery } from '@tanstack/react-query';
import { Card, Space, Table, Tag, Typography } from 'antd';
import { useParams } from 'react-router-dom';
import { reportsApi } from '@/domains/reports/api/reportsApi';
import { queryKeys } from '@/shared/api/queryKeys';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration, safeJsonStringify } from '@/shared/lib/formatters';

export function PublicReportSharePage() {
  const { token = '' } = useParams();
  const reportQuery = useQuery({
    queryKey: queryKeys.reports.publicReport(token),
    queryFn: () => reportsApi.getPublicReport(token),
    enabled: Boolean(token),
  });

  if (reportQuery.isPending) return <LoadingState tip="正在加载公开报告…" fullHeight />;
  if (reportQuery.isError) return <ErrorState error={reportQuery.error} title="报告分享链接无效或已过期" />;

  const report = reportQuery.data;
  return (
    <main className="atp-public-content atp-page-shell">
      <PageHeader
        title={report.title}
        subtitle={`测试报告 · 修订 v${report.revision_no ?? 1}${report.is_current === false ? '（历史修订只读）' : ''} · ${formatDateTime(report.created_at)}`}
        extra={report.is_current === false ? <Tag color="default">历史修订</Tag> : <Tag color="blue">当前修订 v{report.revision_no ?? 1}</Tag>}
      />
      <Card size="small" title="测试结果" extra={
        <Space wrap>{report.allure_versions.map((item) => (
          <Typography.Link key={item.version_id} target="_blank" rel="noreferrer"
            href={`/api/v1/public/reports/${encodeURIComponent(token)}/allure/${item.version_id}/view/index.html`}>
            Allure 版本 {item.version_no}
          </Typography.Link>
        ))}</Space>
      }>
        <Table rowKey={(_, index) => String(index)} size="small" dataSource={report.results}
          scroll={{ x: 650 }} locale={{ emptyText: '此报告暂无用例明细' }} columns={[
            { title: '测试用例', dataIndex: 'case_title' },
            { title: '结果', dataIndex: 'status', render: (value: string) => <StatusTag value={value} /> },
            { title: '耗时', dataIndex: 'duration_ms', render: (value: number) => formatDuration(value) },
            { title: '错误详情', dataIndex: 'error_message' },
          ]} />
        <details className="atp-tool-event">
          <summary>查看报告摘要</summary>
          <pre>{safeJsonStringify(report.summary)}</pre>
        </details>
      </Card>
    </main>
  );
}
