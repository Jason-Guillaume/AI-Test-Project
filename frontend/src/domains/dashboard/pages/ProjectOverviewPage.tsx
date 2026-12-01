/**
 * 项目概览工作台页面：展示组织与项目核心指标、质量趋势图表（ECharts）及近期测试执行记录。
 */
import {
  ApiOutlined,
  BranchesOutlined,
  BugOutlined,
  CheckSquareOutlined,
  RobotOutlined,
} from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Card, Col, Row, Space, Statistic, Table, Tag } from 'antd';
import type * as echarts from 'echarts';
import { useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { dashboardApi } from '@/domains/dashboard/api/dashboardApi';
import { queryKeys } from '@/shared/api/queryKeys';
import { EChartBox } from '@/shared/components/EChartBox';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function ProjectOverviewPage() {
  const navigate = useNavigate();
  const { currentProject, projectId } = useWorkspace();

  const overviewQuery = useQuery({
    queryKey: queryKeys.dashboard.overview,
    queryFn: dashboardApi.overview,
  });

  const trendQuery = useQuery({
    queryKey: queryKeys.reports.trend(projectId ?? 0),
    queryFn: () => dashboardApi.trend(projectId!),
    enabled: Boolean(projectId),
  });

  const runsQuery = useQuery({
    queryKey: queryKeys.testManagement.runs(projectId ?? 0),
    queryFn: () => dashboardApi.recentRuns(projectId!),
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
        axisLabel: { fontSize: 11, color: '#64748b' },
      },
      yAxis: {
        type: 'value',
        min: 0,
        max: 100,
        axisLabel: { formatter: '{value}%', fontSize: 11, color: '#64748b' },
        splitLine: { lineStyle: { color: '#f1f5f9' } },
      },
      series: [
        {
          name: '通过率',
          type: 'line',
          smooth: true,
          symbolSize: 6,
          itemStyle: { color: '#1d4ed8' },
          areaStyle: { color: 'rgba(29, 78, 216, 0.08)' },
          data: points.map((p) => Number((p.pass_rate * (p.pass_rate <= 1 ? 100 : 1)).toFixed(1))),
        },
      ],
    };
  }, [trendQuery.data]);

  if (overviewQuery.isPending) return <LoadingState tip="正在加载项目概览..." />;
  if (overviewQuery.isError) return <ErrorState error={overviewQuery.error} onRetry={overviewQuery.refetch} />;

  const overview = overviewQuery.data;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="项目概览"
        subtitle={
          currentProject
            ? `当前项目：${currentProject.name}（${currentProject.key}）· 质量与研发测试运行总览`
            : '全局可见组织、项目与测试运行概览'
        }
        tags={currentProject ? <Tag color="blue">{currentProject.key}</Tag> : undefined}
        extra={
          <Space size={8} wrap>
            <Button icon={<CheckSquareOutlined />} onClick={() => navigate('/workspace/test-assets')}>
              测试资产
            </Button>
            <Button icon={<ApiOutlined />} onClick={() => navigate('/workspace/api-testing')}>
              接口调试
            </Button>
            <Button icon={<BranchesOutlined />} onClick={() => navigate('/workspace/pipelines')}>
              本地流水线
            </Button>
            <Button type="primary" icon={<RobotOutlined />} onClick={() => navigate('/workspace/agent-workbench')}>
              Agent 工作台
            </Button>
          </Space>
        }
      />

      <Row gutter={[14, 14]}>
        <Col xs={12} md={6}>
          <Card size="small">
            <Statistic title="可见组织数" value={overview.organization_count} />
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card size="small">
            <Statistic title="活跃项目数" value={overview.project_count} />
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card size="small">
            <Statistic title="活跃用户数" value={overview.active_user_count ?? 0} />
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card size="small">
            <Statistic title="近期审计事件" value={overview.recent_audits.length} />
          </Card>
        </Col>
      </Row>

      <Row gutter={[14, 14]}>
        <Col xs={24} lg={14}>
          <Card size="small" title="项目测试通过率趋势" extra={<Tag color="geekblue">ECharts</Tag>}>
            {(trendQuery.data ?? []).length > 0 ? (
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
            <Space direction="vertical" style={{ width: '100%' }} size={10}>
              {[
                { title: '测试资产与用例审核', desc: '树形目录、版本对比、拖拽步骤、导入导出', path: '/workspace/test-assets' },
                { title: '接口调试与契约管理', desc: '目录树、多环境、变量提取、cURL 导出', path: '/workspace/api-testing' },
                { title: '业务场景可视化编排', desc: 'React Flow 流程编排、依赖检查与参数映射', path: '/workspace/scenarios' },
                { title: '本地流水线与制品报告', desc: 'DAG 编排、YAML 编辑、只读日志与 Allure', path: '/workspace/pipelines' },
              ].map((entry) => (
                <div
                  key={entry.path}
                  onClick={() => navigate(entry.path)}
                  style={{
                    padding: '10px 12px',
                    border: '1px solid #e2e8f0',
                    borderRadius: 6,
                    cursor: 'pointer',
                    background: '#f8fafc',
                  }}
                >
                  <div style={{ fontWeight: 600, fontSize: 13 }}>{entry.title}</div>
                  <div style={{ fontSize: 12, color: '#64748b', marginTop: 2 }}>{entry.desc}</div>
                </div>
              ))}
            </Space>
          </Card>
        </Col>
      </Row>

      <Card
        size="small"
        title="近期测试运行记录"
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
          loading={runsQuery.isFetching}
          dataSource={runsQuery.data?.items ?? []}
          locale={{ emptyText: '当前项目暂无运行记录' }}
          columns={[
            { title: '运行名称', dataIndex: 'name', ellipsis: true },
            { title: '类型', dataIndex: 'run_type', width: 110, render: (v: string) => <Tag>{v}</Tag> },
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
