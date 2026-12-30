/**
 * 项目概览工作台页面：仅展示当前选中项目的基本信息、测试资产统计、执行情况与质量趋势，不承担项目管理职责。
 */
import {
  ApiOutlined,
  BranchesOutlined,
  BugOutlined,
  CheckSquareOutlined,
  RobotOutlined,
} from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Card, Col, Descriptions, Row, Space, Statistic, Table, Tag } from 'antd';
import type * as echarts from 'echarts';
import { useMemo } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { dashboardApi } from '@/domains/dashboard/api/dashboardApi';
import { queryKeys } from '@/shared/api/queryKeys';
import { EChartBox } from '@/shared/components/EChartBox';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

const roleLabels: Record<string, string> = { owner: '负责人', tester: '测试成员', viewer: '只读成员' };

export function ProjectOverviewPage() {
  const navigate = useNavigate();
  const { currentProject, projectId, loading: workspaceLoading } = useWorkspace();

  const summaryQuery = useQuery({
    queryKey: queryKeys.dashboard.projectSummary(projectId ?? 0),
    queryFn: () => dashboardApi.projectSummary(projectId!),
    enabled: Boolean(projectId),
  });

  const trendQuery = useQuery({
    queryKey: queryKeys.reports.trend(projectId ?? 0),
    queryFn: () => dashboardApi.trend(projectId!),
    enabled: Boolean(projectId),
  });

  const chartOption = useMemo<echarts.EChartsOption>(() => {
    const points = trendQuery.data ?? [];
    return {
      tooltip: { trigger: 'axis' },
      grid: { left: 42, right: 20, top: 24, bottom: 28 },
      xAxis: {
        type: 'category',
        data: points.map((p) => p.name || `#${p.run_id}`),
        axisLabel: { fontSize: 12 },
      },
      yAxis: {
        type: 'value',
        min: 0,
        max: 100,
        axisLabel: { formatter: '{value}%', fontSize: 12 },
      },
      series: [
        {
          name: '通过率',
          type: 'line',
          smooth: true,
          symbolSize: 6,
          areaStyle: { opacity: 0.10 },
          data: points.map((p) => p.total_count > 0 ? Number((100 * p.passed_count / p.total_count).toFixed(1)) : null),
        },
      ],
    };
  }, [trendQuery.data]);

  if (workspaceLoading) return <LoadingState tip="正在加载工作台项目..." />;
  if (!projectId || !currentProject) return <ProjectRequiredState />;
  if (summaryQuery.isPending) return <LoadingState tip="正在加载项目概览..." />;
  if (summaryQuery.isError) return <ErrorState error={summaryQuery.error} onRetry={summaryQuery.refetch} />;

  const summary = summaryQuery.data;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="项目概览"
        subtitle={currentProject.name}
        tags={
          <Space size={6}>
            <Tag color="blue">{currentProject.key}</Tag>
            {currentProject.my_role ? <Tag color="geekblue">角色：{roleLabels[currentProject.my_role] ?? currentProject.my_role}</Tag> : null}
          </Space>
        }
        extra={
          <Space size={8} wrap>
            <Button icon={<CheckSquareOutlined />} onClick={() => navigate('/workspace/test-cases')}>
              测试资产
            </Button>
            <Button icon={<ApiOutlined />} onClick={() => navigate('/workspace/api-testing')}>
              接口调试
            </Button>
            <Button icon={<BranchesOutlined />} onClick={() => navigate('/workspace/pipelines')}>
              本地流水线
            </Button>
            <Button type="primary" icon={<RobotOutlined />} onClick={() => navigate('/workspace/ai/workbench')}>
              Agent 工作台
            </Button>
          </Space>
        }
      />

      <Card size="small" title="当前项目基本信息">
        <Descriptions size="small" column={{ xs: 1, sm: 2, md: 3, lg: 4, xl: 4, xxl: 4 }}>
          <Descriptions.Item label="项目名称">{currentProject.name}</Descriptions.Item>
          <Descriptions.Item label="项目标识">
            <Tag>{currentProject.key}</Tag>
          </Descriptions.Item>
          <Descriptions.Item label="我的项目角色">{roleLabels[currentProject.my_role ?? ''] ?? '—'}</Descriptions.Item>
          <Descriptions.Item label="最近更新">{formatDateTime(currentProject.updated_at)}</Descriptions.Item>
          <Descriptions.Item label="项目描述" span={{ xs: 1, sm: 2, md: 2, lg: 4, xl: 4, xxl: 4 }}>
            {currentProject.description || '暂无项目描述'}
          </Descriptions.Item>
        </Descriptions>
      </Card>

      <div className="atp-metrics atp-surface">
        <Statistic title="测试用例" value={summary.testCaseTotal} />
        <Statistic title="接口定义" value={summary.apiTotal} />
        <Statistic title="累计执行" value={summary.runTotal} />
        <Statistic title="待处理缺陷" value={summary.defects.open_count} />
      </div>

      <Row gutter={[16, 16]}>
        <Col xs={24} lg={14}>
          <Card size="small" title="测试通过率趋势">
            {trendQuery.isError ? <ErrorState error={trendQuery.error} onRetry={trendQuery.refetch} /> : trendQuery.isPending ? <LoadingState /> : trendQuery.data.length > 0 ? (
              <EChartBox option={chartOption} height={240} />
            ) : (
              <EmptyState description="当前项目暂无测试执行趋势数据，执行测试计划后将自动绘制趋势图" />
            )}
          </Card>
        </Col>
        <Col xs={24} lg={10}>
          <Card
            size="small"
            title="高频测试入口"
            extra={
              <Button type="link" size="small" icon={<BugOutlined />} onClick={() => navigate('/workspace/defects')}>
                查看缺陷
              </Button>
            }
          >
            <div className="atp-quick-links">
              {[
                { title: '测试资产与用例审核', path: '/workspace/test-cases' },
                { title: '接口调试与契约管理', path: '/workspace/api-testing' },
                { title: '业务场景编排', path: '/workspace/scenarios' },
                { title: '本地流水线与报告', path: '/workspace/pipelines' },
              ].map((entry) => <Link key={entry.path} to={entry.path}>{entry.title}</Link>)}
            </div>
          </Card>
        </Col>
      </Row>

      <Row gutter={[16, 16]}>
        <Col xs={24} lg={14}>
          <Card size="small" title="近 14 天缺陷变化">
            <EChartBox height={210} option={{
              tooltip: { trigger: 'axis' },
              legend: { top: 0 },
              grid: { left: 40, right: 20, top: 36, bottom: 28 },
              xAxis: { type: 'category', data: summary.defects.trend.map((item) => item.date) },
              yAxis: { type: 'value', minInterval: 1 },
              series: [
                { name: '新增', type: 'bar', data: summary.defects.trend.map((item) => item.created_count) },
                { name: '已修复', type: 'bar', data: summary.defects.trend.map((item) => item.resolved_count) },
              ],
            }} />
          </Card>
        </Col>
        <Col xs={24} lg={10}>
          <Card size="small" title="最近一次本地流水线">
            {summary.latestPipeline ? (
              <Space wrap>
                <Link to="/workspace/pipelines">{summary.latestPipeline.name}</Link>
                <StatusTag value={summary.latestPipeline.status} />
                <span>{formatDuration(summary.latestPipeline.duration_ms)}</span>
              </Space>
            ) : <EmptyState description="当前项目暂无本地流水线记录" />}
          </Card>
        </Col>
      </Row>

      <Card
        size="small"
        title="近期测试执行记录"
        extra={
          <Button type="link" size="small" onClick={() => navigate('/workspace/reports')}>
            全部报告
          </Button>
        }
      >
        <Table
          rowKey="id"
          size="small"
          pagination={false}
          scroll={{ x: 680 }}
          loading={summaryQuery.isFetching}
          dataSource={summary.recentRuns}
          locale={{ emptyText: '当前项目暂无运行记录' }}
          columns={[
            { title: '运行名称', dataIndex: 'name', ellipsis: true },
            { title: '类型', dataIndex: 'run_type', width: 110, render: (v: string) => <Tag>{v === 'pipeline' ? '本地流水线' : v}</Tag> },
            { title: '状态', dataIndex: 'status', width: 100, render: (v: string) => <StatusTag value={v} /> },
            {
              title: '通过 / 总数',
              width: 110,
              render: (_, r) => `${r.passed_count} / ${r.total_count}`,
            },
            { title: '耗时', dataIndex: 'duration_ms', width: 100, render: (v: number) => formatDuration(v) },
            { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
          ]}
        />
      </Card>
    </div>
  );
}
