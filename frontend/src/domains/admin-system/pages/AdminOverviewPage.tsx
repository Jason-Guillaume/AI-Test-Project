/**
 * 系统管理概览页：展示真实组织/项目/账号指标、服务健康探针与快捷治理入口。
 */
import { ReloadOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Card, Col, Descriptions, Row, Space, Statistic, Tag } from 'antd';
import { useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { adminSystemApi } from '@/domains/admin-system/api/adminSystemApi';
import { httpClient } from '@/shared/api/httpClient';
import type { DashboardOverviewOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';

const QUICK_LINKS = [
  { to: '/admin/organizations', title: '组织管理', desc: '维护组织与成员角色' },
  { to: '/admin/projects', title: '项目管理', desc: '管理项目生命周期与归档恢复' },
  { to: '/admin/users', title: '用户管理', desc: '账号开通、启停与密码重置' },
  { to: '/admin/permissions', title: '权限与凭据', desc: 'API 令牌签发与 RBAC 边界' },
  { to: '/admin/models', title: 'AI 模型管理', desc: '模型供应商与 RAG 向量/重排绑定' },
  { to: '/admin/settings', title: '系统配置', desc: '服务就绪状态与运行环境核查' },
];

export function AdminOverviewPage() {
  const location = useLocation();
  const routeNotice = (location.state as { notice?: string } | null)?.notice ?? null;
  const [noticeDismissed, setNoticeDismissed] = useState(false);

  const overview = useQuery({
    queryKey: ['admin', 'overview'],
    queryFn: () => httpClient.get<DashboardOverviewOut>('/dashboard/overview').then((res) => res.data),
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
    void healthQuery.refetch();
    void readinessQuery.refetch();
  };

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="管理概览"
        subtitle="查看平台组织、项目、账号规模及服务运行健康状态。"
        extra={
          <Button icon={<ReloadOutlined />} onClick={handleRefresh} loading={overview.isFetching}>
            刷新指标
          </Button>
        }
      />
      {routeNotice && !noticeDismissed && (
        <Alert
          type="info"
          showIcon
          closable
          message={routeNotice}
          onClose={() => setNoticeDismissed(true)}
        />
      )}
      {overview.isPending && <LoadingState />}
      {overview.isError && <ErrorState error={overview.error} onRetry={overview.refetch} />}
      {overview.data && (
        <>
          <div className="atp-metrics atp-surface">
            <Statistic title="组织总数" value={overview.data.organization_count} />
            <Statistic title="活跃项目" value={overview.data.active_project_count} />
            <Statistic title="已归档项目" value={overview.data.archived_project_count} />
            <Statistic title="活跃用户" value={overview.data.active_user_count ?? '—'} />
            <Statistic title="账号总数" value={overview.data.total_user_count ?? '—'} />
            <Statistic title="平台管理员" value={overview.data.admin_user_count ?? '—'} />
          </div>
          <Row gutter={[16, 16]}>
            <Col xs={24} lg={10}>
              <Card size="small" title="服务健康与就绪状态" extra={<Link to="/admin/settings">系统配置</Link>}>
                <Descriptions column={1} size="small" bordered>
                  <Descriptions.Item label="服务存活探针（/healthz）">
                    {healthQuery.isPending ? (
                      <Tag>检测中</Tag>
                    ) : healthQuery.isError ? (
                      <Tag color="error">异常</Tag>
                    ) : (
                      <Tag color="success">{healthQuery.data?.status ?? 'ok'}</Tag>
                    )}
                  </Descriptions.Item>
                  <Descriptions.Item label="数据库就绪探针（/readyz）">
                    {readinessQuery.isPending ? (
                      <Tag>检测中</Tag>
                    ) : readinessQuery.isError ? (
                      <Tag color="error">未就绪</Tag>
                    ) : (
                      <Tag color="success">{readinessQuery.data?.status ?? 'ready'}</Tag>
                    )}
                  </Descriptions.Item>
                  <Descriptions.Item label="项目总数（含归档）">
                    {overview.data.project_count} 个
                  </Descriptions.Item>
                </Descriptions>
              </Card>
            </Col>
            <Col xs={24} lg={14}>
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
