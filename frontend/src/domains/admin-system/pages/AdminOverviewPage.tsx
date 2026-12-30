/**
 * 平台系统管理概览页：真实运营指标、时间/组织筛选、按日执行趋势与状态分布 ECharts 图表、
 * 模型配置累计用量、可测量运行健康探针与治理快捷入口（不含任何审计日志用户界面）。
 */
import { RemoteResourceSelect } from '@/shared/components/RemoteResourceSelect';
import { ReloadOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Card, Col, Row, Select, Space, Statistic, Typography } from 'antd';
import { useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { adminSystemApi } from '@/domains/admin-system/api/adminSystemApi';
import { PlatformHealthCard } from '@/domains/admin-system/components/PlatformHealthCard';
import { PlatformTrendCharts } from '@/domains/admin-system/components/PlatformTrendCharts';
import { httpClient } from '@/shared/api/httpClient';
import type { DashboardOverviewOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';
import { formatDateTime } from '@/shared/lib/formatters';

const QUICK_LINKS = [
  { to: '/admin/organizations', title: '组织管理', desc: '维护组织与成员角色' },
  { to: '/admin/projects', title: '项目管理', desc: '管理项目生命周期与归档恢复' },
  { to: '/admin/users', title: '用户管理', desc: '账号开通、启停与密码重置' },
  { to: '/admin/permissions', title: '权限与凭据', desc: 'API 令牌签发与 RBAC 边界' },
  { to: '/admin/models', title: 'AI 模型管理', desc: '模型供应商与 RAG 向量/重排绑定' },
  { to: '/admin/settings', title: '系统配置', desc: '服务就绪状态与运行环境核查' },
];

const RANGE_OPTIONS = [
  { value: 7, label: '近 7 天' },
  { value: 14, label: '近 14 天' },
  { value: 30, label: '近 30 天' },
  { value: 90, label: '近 90 天' },
];

export function AdminOverviewPage() {
  const location = useLocation();
  const routeNotice = (location.state as { notice?: string } | null)?.notice ?? null;
  const [noticeDismissed, setNoticeDismissed] = useState(false);
  const [days, setDays] = useState<number>(14);
  const [orgId, setOrgId] = useState<number | undefined>(undefined);

  const overview = useQuery({
    queryKey: ['admin', 'overview'],
    queryFn: () => httpClient.get<DashboardOverviewOut>('/dashboard/overview').then((res) => res.data),
  });
  const dashboardQuery = useQuery({
    queryKey: ['admin', 'platform-dashboard', days, orgId ?? 'all'],
    queryFn: () => adminSystemApi.getPlatformDashboard({ days, organization_id: orgId }),
  });
  const healthQuery = useQuery({
    queryKey: ['admin', 'overview-health'],
    queryFn: () => adminSystemApi.checkHealth(),
  });
  const readinessQuery = useQuery({
    queryKey: ['admin', 'overview-readiness'],
    queryFn: () => adminSystemApi.checkReadiness(),
  });

  const handleRefresh = () => {
    void overview.refetch();
    void dashboardQuery.refetch();
    void healthQuery.refetch();
    void readinessQuery.refetch();
  };

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="平台运营概览"
        subtitle="真实聚合平台组织、项目、账号规模、流水线与 Agent 执行趋势、模型用量及可测量服务运行健康。"
        extra={
          <Space wrap>
            <Select style={{ width: 110 }} value={days} onChange={setDays} options={RANGE_OPTIONS} />
            <RemoteResourceSelect
              allowClear
              style={{ width: 180 }}
              placeholder="全部组织"
              value={orgId}
              onChange={id => setOrgId(id ? Number(id) : undefined)}
              queryKeyPrefix={['organizations', 'overview']}
              fetchPage={async params => {
                const { items, total } = await adminSystemApi.listOrganizations(params);
                return { total, items: items.map(o => ({ value: o.id, label: o.name })) };
              }}
            />
            <Button
              icon={<ReloadOutlined />}
              onClick={handleRefresh}
              loading={overview.isFetching || dashboardQuery.isFetching}
            >
              刷新指标
            </Button>
          </Space>
        }
      />

      {routeNotice && !noticeDismissed ? (
        <Alert type="info" showIcon closable message={routeNotice} onClose={() => setNoticeDismissed(true)} />
      ) : null}

      {dashboardQuery.data?.refreshed_at ? (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          最近刷新：{formatDateTime(dashboardQuery.data.refreshed_at)} · 时间窗口：近 {dashboardQuery.data.range.days} 天（
          {dashboardQuery.data.range.timezone} 按日切分）
        </Typography.Text>
      ) : null}

      {overview.isPending && <LoadingState />}
      {overview.isError && <ErrorState error={overview.error} onRetry={overview.refetch} />}
      {overview.data && (
        <>
          <div className="atp-metrics atp-surface">
            <Statistic title={<Link to="/admin/organizations">组织总数</Link>} value={overview.data.organization_count} />
            <Statistic
              title={<Link to="/admin/projects">活跃项目</Link>}
              value={overview.data.active_project_count}
              suffix={`/ ${overview.data.project_count}`}
            />
            <Statistic
              title={<Link to="/admin/users">活跃账号</Link>}
              value={overview.data.active_user_count ?? '—'}
              suffix={overview.data.total_user_count != null ? `/ ${overview.data.total_user_count}` : undefined}
            />
            <Statistic title={`流水线运行（近 ${days} 天）`} value={dashboardQuery.data?.kpis.pipeline_runs ?? '—'} />
            <Statistic title={`Agent 任务（近 ${days} 天）`} value={dashboardQuery.data?.kpis.agent_tasks ?? '—'} />
            <Statistic title={`Agent 作业（近 ${days} 天）`} value={dashboardQuery.data?.kpis.agent_jobs ?? '—'} />
          </div>

          {dashboardQuery.isError ? (
            <ErrorState error={dashboardQuery.error} onRetry={dashboardQuery.refetch} />
          ) : dashboardQuery.data ? (
            <PlatformTrendCharts data={dashboardQuery.data} />
          ) : null}

          <Row gutter={[16, 16]}>
            <Col xs={24} lg={11}>
              <PlatformHealthCard
                health={dashboardQuery.data?.health}
                probeHealth={healthQuery.data}
                probeHealthError={healthQuery.isError}
                probeReadiness={readinessQuery.data}
                probeReadinessError={readinessQuery.isError}
                projectCount={overview.data.project_count}
              />
            </Col>
            <Col xs={24} lg={13}>
              <Card size="small" title="平台治理快捷入口">
                <Row gutter={[12, 12]}>
                  {QUICK_LINKS.map((item) => (
                    <Col xs={24} sm={12} key={item.to}>
                      <Card size="small" hoverable>
                        <Space direction="vertical" size={2}>
                          <Link to={item.to} style={{ fontWeight: 600 }}>
                            {item.title}
                          </Link>
                          <span className="atp-muted">{item.desc}</span>
                        </Space>
                      </Card>
                    </Col>
                  ))}
                </Row>
              </Card>
            </Col>
          </Row>
        </>
      )}
    </div>
  );
}
