/**
 * 平台运营看板趋势与分布图表：基于真实数据库聚合数据渲染按日执行量、状态分布与模型配置累计用量。
 */
import { Card, Col, Row, Table, Tag, Typography } from 'antd';
import type { EChartsOption } from 'echarts';
import { useMemo } from 'react';
import { Link } from 'react-router-dom';
import type { PlatformDashboardData, PlatformModelUsageRow } from '@/domains/admin-system/api/adminSystemApi';
import { EChartBox } from '@/shared/components/EChartBox';
import { EmptyState } from '@/shared/components/StateViews';

const STATUS_KEYS = ['succeeded', 'failed', 'cancelled', 'timed_out', 'running', 'queued'] as const;
const STATUS_LABELS: Record<string, string> = {
  succeeded: '成功',
  failed: '失败',
  cancelled: '已取消',
  timed_out: '已超时',
  running: '运行中',
  queued: '排队中',
};

const MODEL_KIND_LABELS: Record<string, string> = {
  chat: '对话模型',
  embedding: '向量模型',
  rerank: '重排模型',
  vision: '视觉模型',
};

export function PlatformTrendCharts({ data }: { data: PlatformDashboardData }) {
  const dailyOption = useMemo<EChartsOption>(() => {
    const dates = data.daily.map((d) => d.date.slice(5));
    return {
      tooltip: { trigger: 'axis' },
      legend: { bottom: 0, data: ['流水线运行', 'Agent 作业', '其他作业'] },
      grid: { left: 42, right: 16, top: 20, bottom: 38 },
      xAxis: { type: 'category', data: dates },
      yAxis: { type: 'value', minInterval: 1 },
      series: [
        { name: '流水线运行', type: 'bar', stack: 'jobs', data: data.daily.map((d) => d.pipeline) },
        { name: 'Agent 作业', type: 'bar', stack: 'jobs', data: data.daily.map((d) => d.agent) },
        { name: '其他作业', type: 'bar', stack: 'jobs', data: data.daily.map((d) => d.other) },
      ],
    };
  }, [data.daily]);

  const statusOption = useMemo<EChartsOption>(() => {
    const pipe = data.status_distribution.pipeline ?? {};
    const agent = data.status_distribution.agent ?? {};
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { bottom: 0, data: ['流水线', 'Agent'] },
      grid: { left: 42, right: 16, top: 20, bottom: 38 },
      xAxis: { type: 'category', data: STATUS_KEYS.map((k) => STATUS_LABELS[k]) },
      yAxis: { type: 'value', minInterval: 1 },
      series: [
        { name: '流水线', type: 'bar', data: STATUS_KEYS.map((k) => pipe[k] ?? 0) },
        { name: 'Agent', type: 'bar', data: STATUS_KEYS.map((k) => agent[k] ?? 0) },
      ],
    };
  }, [data.status_distribution]);

  const hasExecution =
    data.kpis.pipeline_runs + data.kpis.agent_jobs + data.kpis.other_jobs > 0;

  return (
    <Row gutter={[16, 16]}>
      <Col xs={24} lg={14}>
        <Card
          size="small"
          title={`每日执行量趋势（近 ${data.range.days} 天 · ${data.range.timezone}）`}
          extra={<Typography.Text type="secondary">数据库实时聚合</Typography.Text>}
        >
          {hasExecution ? (
            <EChartBox option={dailyOption} height={250} />
          ) : (
            <EmptyState description={`近 ${data.range.days} 天内暂无流水线或 Agent 作业记录`} />
          )}
        </Card>
      </Col>

      <Col xs={24} lg={10}>
        <Card size="small" title={`执行状态分布（近 ${data.range.days} 天）`}>
          {hasExecution ? (
            <EChartBox option={statusOption} height={250} />
          ) : (
            <EmptyState description="当前时间窗口内无执行状态样本" />
          )}
        </Card>
      </Col>

      <Col xs={24}>
        <Card
          size="small"
          title="模型配置与累计 Token 用量（按类型 / 供应商）"
          extra={
            <Typography.Text type="secondary">
              {data.model_usage_scope} · <Link to="/admin/models">前往模型管理</Link>
            </Typography.Text>
          }
        >
          <Table<PlatformModelUsageRow>
            rowKey={(r) => `${r.model_kind}-${r.provider}`}
            size="small"
            pagination={false}
            dataSource={data.model_usage}
            locale={{ emptyText: '当前范围内尚未配置模型供应商' }}
            columns={[
              {
                title: '模型类型',
                dataIndex: 'model_kind',
                width: 130,
                render: (v: string) => <Tag color="blue">{MODEL_KIND_LABELS[v] ?? v}</Tag>,
              },
              { title: '供应商', dataIndex: 'provider', width: 160 },
              {
                title: '活跃 / 总配置数',
                width: 140,
                render: (_, r) => `${r.active_count} / ${r.model_count}`,
              },
              {
                title: '实际累计 Tokens',
                dataIndex: 'total_tokens',
                render: (v: number) => v.toLocaleString(),
              },
              {
                title: '估算累计 Tokens',
                dataIndex: 'estimated_tokens',
                render: (v: number) => v.toLocaleString(),
              },
            ]}
          />
        </Card>
      </Col>
    </Row>
  );
}
