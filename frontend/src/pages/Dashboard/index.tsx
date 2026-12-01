/**
 * 工作台概览页面：真实展示当前用户可见的组织数、项目数、活跃用户数及最近操作审计。
 */
import { ProCard } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { Col, Row, Statistic, Table, Tag } from 'antd';
import dayjs from 'dayjs';
import { dashboardApi, type AuditLogOut } from '@/api/endpoints';
import { PageShell } from '@/components/PageShell';
import { ErrorView, LoadingView } from '@/components/StatusView';

export function DashboardPage() {
  const overviewQuery = useQuery({
    queryKey: ['dashboard', 'overview'],
    queryFn: () => dashboardApi.overview(),
  });

  if (overviewQuery.isPending) return <LoadingView />;
  if (overviewQuery.isError) {
    return (
      <PageShell title="工作台">
        <ErrorView error={overviewQuery.error} onRetry={() => void overviewQuery.refetch()} />
      </PageShell>
    );
  }

  const data = overviewQuery.data;

  return (
    <PageShell title="工作台" subTitle="平台核心资源统计与近期操作动态">
      <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
        <Col xs={24} sm={8}>
          <ProCard bordered>
            <Statistic title="可见组织数" value={data.organization_count} />
          </ProCard>
        </Col>
        <Col xs={24} sm={8}>
          <ProCard bordered>
            <Statistic title="可见项目数" value={data.project_count} />
          </ProCard>
        </Col>
        {data.active_user_count !== null && data.active_user_count !== undefined ? (
          <Col xs={24} sm={8}>
            <ProCard bordered>
              <Statistic title="活跃用户数" value={data.active_user_count} />
            </ProCard>
          </Col>
        ) : null}
      </Row>

      <ProCard title="近期操作审计" bordered>
        <Table<AuditLogOut>
          rowKey="id"
          pagination={false}
          dataSource={data.recent_audits}
          columns={[
            { title: '操作人', dataIndex: 'actor_username', width: 140 },
            {
              title: '动作',
              dataIndex: 'action',
              width: 200,
              render: (v: string) => <Tag color="geekblue">{v}</Tag>,
            },
            { title: '摘要', dataIndex: 'summary' },
            {
              title: '时间',
              dataIndex: 'created_at',
              width: 180,
              render: (v: string) => dayjs(v).format('YYYY-MM-DD HH:mm:ss'),
            },
          ]}
        />
      </ProCard>
    </PageShell>
  );
}
