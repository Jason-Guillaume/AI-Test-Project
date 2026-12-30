/**
 * 报告中心页面：历史通过率趋势图（ECharts）、报告列表、失败用例下钻、Allure 报告入口与公开分享。
 */
import { HistoryOutlined, LinkOutlined, ShareAltOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Descriptions, Drawer, Select, Space, Table, Tag } from 'antd';
import type * as echarts from 'echarts';
import { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { reportsApi } from '@/domains/reports/api/reportsApi';
import { AllureVersionsDrawer } from '@/domains/reports/components/AllureVersionsDrawer';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ReportOut } from '@/shared/api/types';
import { EChartBox } from '@/shared/components/EChartBox';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { useRegisterPageContext } from '@/shared/context/PageContext';
import { formatDateTime, formatDuration, safeJsonStringify } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function ReportsPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();
  const [params, setParams] = useSearchParams();
  const [selected, setActiveReport] = useState<ReportOut | null>(null);
  const reportId = selected?.id ?? Number(params.get('report'));
  const detailQuery = useQuery({
    queryKey: ['project', projectId, 'report-detail', reportId],
    queryFn: () => reportsApi.getDetail(projectId!, reportId),
    enabled: Boolean(projectId && reportId),
  });
  const activeReport = selected ?? detailQuery.data?.report;
  const [allureDrawerOpen, setAllureDrawerOpen] = useState(false);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [reportType, setReportType] = useState<string | undefined>(undefined);

  useEffect(() => {
    setPage(1);
    setReportType(undefined);
    setActiveReport(null);
  }, [projectId]);

  useRegisterPageContext(
    {
      resource_type: 'report',
      resource_ids: activeReport ? [activeReport.id] : [],
      allowed_actions: ['read', 'propose_draft'],
      summary: activeReport ? `测试报告：${activeReport.title}` : '测试报告与趋势中心',
    },
    [activeReport?.id, activeReport?.title],
  );

  const handleOpenAllureOnline = async (reportId: number) => {
    try {
      const share = await reportsApi.share(projectId!, reportId);
      const versionsResp = await reportsApi.listAllureVersionsPaged(projectId!, { report_id: reportId, page: 1, page_size: 1 });
      const latest = versionsResp.items?.[0];
      if (!latest) { message.warning('该报告暂无可在线查看的 Allure 静态版本'); return; }
      window.open(`${window.location.origin}/api/v1/public/reports/${share.share_token}/allure/${latest.id}/view/index.html`, '_blank', 'noopener,noreferrer');
    } catch (cause) { message.error(getErrorMessage(cause, '打开在线 Allure 报告失败')); }
  };

  const handleDownloadAllure = async (artifactId: number, reportId: number) => {
    try {
      const resp = await httpClient.get<Blob>(`/projects/${projectId}/artifacts/${artifactId}/download`, { responseType: 'blob' });
      const url = URL.createObjectURL(resp.data);
      const a = document.createElement('a');
      a.href = url; a.download = `allure-report-${reportId}.zip`; a.click(); URL.revokeObjectURL(url);
    } catch (cause) { message.error(getErrorMessage(cause, '下载 Allure 归档失败')); }
  };

  const listQuery = useQuery({
    queryKey: [...queryKeys.reports.list(projectId ?? 0), page, pageSize, reportType],
    queryFn: () => reportsApi.list(projectId!, { page, page_size: pageSize, report_type: reportType }),
    enabled: Boolean(projectId),
  });

  const trendQuery = useQuery({
    queryKey: queryKeys.reports.trend(projectId ?? 0),
    queryFn: () => reportsApi.trend(projectId!),
    enabled: Boolean(projectId),
  });



  const retryPublish = useMutation({
    mutationFn: (reportId: number) => reportsApi.retryPublish(projectId!, reportId),
    onSuccess: () => {
      message.success('报告发布重试成功');
      void queryClient.invalidateQueries({ queryKey: queryKeys.reports.list(projectId ?? 0) });
      void detailQuery.refetch();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const shareMutation = useMutation({
    mutationFn: (reportId: number) => reportsApi.share(projectId!, reportId),
    onSuccess: ({ share_token }) => {
      const url = `${window.location.origin}/share/reports/${share_token}`;
      void navigator.clipboard.writeText(url).catch(() => undefined);
      message.success('报告公开分享链接已生成并复制到剪贴板');
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const trendOption = useMemo<echarts.EChartsOption>(() => {
    const pts = trendQuery.data ?? [];
    return {
      tooltip: { trigger: 'axis' },
      legend: { data: ['通过率 (%)', '失败用例数'], top: 0, textStyle: { fontSize: 12 } },
      grid: { left: 45, right: 45, top: 32, bottom: 26 },
      xAxis: { type: 'category', data: pts.map((p) => p.name || `#${p.run_id}`) },
      yAxis: [
        { type: 'value', name: '通过率', min: 0, max: 100 },
        { type: 'value', name: '失败数', minInterval: 1 },
      ],
      series: [
        {
          name: '通过率 (%)',
          type: 'line',
          smooth: true,
          data: pts.map((p) => p.total_count > 0 ? Number((100 * p.passed_count / p.total_count).toFixed(1)) : null),
        },
        {
          name: '失败用例数',
          type: 'bar',
          yAxisIndex: 1,
          barMaxWidth: 20,
          data: pts.map((p) => p.failed_count),
        },
      ],
    };
  }, [trendQuery.data]);

  if (!projectId) return <ProjectRequiredState />;
  if (listQuery.isError) return <ErrorState error={listQuery.error} onRetry={listQuery.refetch} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="报告中心"
        subtitle="质量趋势分析、执行报告归档、失败明细下钻、Allure 在线报告入口与只读公开分享"
      />

      <Card size="small" title="历史执行趋势">
        {trendQuery.isError ? <ErrorState error={trendQuery.error} onRetry={trendQuery.refetch} /> : trendQuery.isPending ? <LoadingState /> : trendQuery.data.length > 0 ? (
          <EChartBox option={trendOption} height={240} />
        ) : (
          <EmptyState description="暂无趋势数据，运行用例或执行集后查看趋势" action={<Button href="/workspace/test-cases">前往用例库</Button>} />
        )}
      </Card>

      <Card
        size="small"
        title={`测试报告列表 (${listQuery.data?.total ?? 0})`}
        extra={
          <Space>
            <Button size="small" icon={<HistoryOutlined />} onClick={() => setAllureDrawerOpen(true)}>Allure 版本分页</Button>
            <Select
            allowClear
            size="small"
            placeholder="按报告类型筛选"
            style={{ width: 150 }}
            value={reportType}
            onChange={(val) => {
              setReportType(val);
              setPage(1);
            }}
            options={[
              { value: 'local_pipeline', label: '本地流水线' },
              { value: 'api', label: '接口测试' },
              { value: 'scenario', label: '业务场景' },
              { value: 'ui', label: 'Web UI' },
              { value: 'security', label: '安全扫描' },
              { value: 'plan', label: '测试计划' },
              { value: 'manual', label: '手工测试' },
            ]}
          />
          </Space>
        }
      >
        <Table
          size="small"
          rowKey="id"
          loading={listQuery.isFetching}
          dataSource={listQuery.data?.items ?? []}
          pagination={{
            current: page,
            pageSize,
            total: listQuery.data?.total ?? 0,
            showSizeChanger: true,
            pageSizeOptions: [10, 20, 50, 100],
            showTotal: (t) => `共 ${t} 份报告`,
            onChange: (nextPage, nextSize) => {
              setPage(nextSize !== pageSize ? 1 : nextPage);
              setPageSize(nextSize);
            },
          }}
          columns={[
            {
              title: '报告标题',
              render: (_, r) => (
                <Space size={6} wrap>
                  <span>{r.title}</span>
                  <Tag color={r.is_current ? 'blue' : 'default'}>
                    {`v${r.revision_no ?? 1}${r.is_current ? ' 当前' : ' 历史修订'}`}
                  </Tag>
                  {r.publication_status && r.publication_status !== 'published' ? (
                    <Tag color="error">发布失败</Tag>
                  ) : null}
                </Space>
              ),
            },
            { title: '类型', dataIndex: 'report_type', width: 110, render: (v: string) => <Tag>{v}</Tag> },
            { title: '关联运行 ID', dataIndex: 'run_id', width: 100, render: (v: number | null) => (v ? `#${v}` : '-') },
            { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
            {
              title: '操作',
              width: 240,
              render: (_, r) => (
                <Space size={4}>
                  <Button size="small" type="link" onClick={() => setActiveReport(r)}>
                    查看详情
                  </Button>
                  {r.publication_status && r.publication_status !== 'published' ? (
                    <Button size="small" type="link" loading={retryPublish.isPending} onClick={() => retryPublish.mutate(r.id)}>
                      重试发布
                    </Button>
                  ) : null}
                  {r.allure_artifact_id ? (
                    <>
                      <Button size="small" type="link" icon={<LinkOutlined />} onClick={() => void handleOpenAllureOnline(r.id)}>在线 Allure</Button>
                      <Button size="small" type="link" onClick={() => void handleDownloadAllure(r.allure_artifact_id!, r.id)}>下载 ZIP</Button>
                    </>
                  ) : null}
                  <Button size="small" type="link" icon={<ShareAltOutlined />} onClick={() => shareMutation.mutate(r.id)}>分享</Button>
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <Drawer
        title={activeReport ? `报告详情 · ${activeReport.title}` : '报告详情'}
        open={Boolean(activeReport)}
        onClose={() => { setActiveReport(null); setParams((p) => { p.delete("report"); return p; }, { replace: true }); }}
        width={760}
      >
        {activeReport ? (
          <Space direction="vertical" style={{ width: '100%' }} size={16}>
            <Descriptions bordered size="small" column={2}>
              <Descriptions.Item label="报告类型">{activeReport.report_type}</Descriptions.Item>
              <Descriptions.Item label="修订版本">
                <Tag color={activeReport.is_current ? 'blue' : 'default'}>
                  {`修订 v${activeReport.revision_no ?? 1}${activeReport.is_current ? '（当前）' : '（历史只读）'}`}
                </Tag>
              </Descriptions.Item>
              <Descriptions.Item label="生成时间">{formatDateTime(activeReport.created_at)}</Descriptions.Item>
              <Descriptions.Item label="修订说明">{activeReport.amendment_reason || '原始发布'}</Descriptions.Item>
              <Descriptions.Item label="汇总指标" span={2}>
                <pre style={{ margin: 0, fontSize: 12 }}>{safeJsonStringify(activeReport.summary_json)}</pre>
              </Descriptions.Item>
            </Descriptions>

            {activeReport.run_id ? (
              <Table
                size="small"
                rowKey="id"
                loading={detailQuery.isFetching}
                dataSource={detailQuery.data?.results ?? []}
                pagination={{
                  defaultPageSize: 50,
                  showSizeChanger: true,
                  pageSizeOptions: [20, 50, 100, 200],
                  showTotal: (t) => `共 ${t} 条明细`,
                }}
                columns={[
                  { title: '用例标题', dataIndex: 'case_title' },
                  { title: '状态', dataIndex: 'status', width: 85, render: (v: string) => <StatusTag value={v} /> },
                  { title: '耗时', dataIndex: 'duration_ms', width: 90, render: (v: number) => formatDuration(v) },
                  { title: '失败原因', dataIndex: 'error_message', ellipsis: true },
                ]}
              />
            ) : null}
          </Space>
        ) : null}
      </Drawer>
      <AllureVersionsDrawer projectId={projectId} open={allureDrawerOpen} onClose={() => setAllureDrawerOpen(false)} />
    </div>
  );
}
