/**
 * 系统管理后台 - 系统配置与运行态基线页面：展示后端实时健康探针与 V2 架构合规策略。
 */
import { ReloadOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Card, Descriptions, Tag } from 'antd';
import { adminSystemApi } from '@/domains/admin-system/api/adminSystemApi';
import { PageHeader } from '@/shared/components/PageHeader';

export function SystemSettingsPage() {
  const healthQuery = useQuery({
    queryKey: ['system', 'healthz'],
    queryFn: adminSystemApi.checkHealth,
  });

  const readyQuery = useQuery({
    queryKey: ['system', 'readyz'],
    queryFn: adminSystemApi.checkReadiness,
  });

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="系统配置"
        subtitle="查看后端存活状态与依赖就绪情况。"
        extra={
          <Button icon={<ReloadOutlined />} loading={healthQuery.isFetching || readyQuery.isFetching} onClick={() => { void healthQuery.refetch(); void readyQuery.refetch(); }}>
            刷新探针
          </Button>
        }
      />

      <Card size="small" title="服务运行状态">
        <Descriptions size="small" column={1}>
          <Descriptions.Item label="后端存活">
            <Tag color={healthQuery.isError ? 'error' : healthQuery.data ? 'success' : 'processing'}>
              {healthQuery.isError ? '连接异常' : healthQuery.data ? '正常' : '探测中'}
            </Tag>
          </Descriptions.Item>
          <Descriptions.Item label="依赖就绪">
            <Tag color={readyQuery.isError ? 'error' : readyQuery.data ? 'success' : 'processing'}>
              {readyQuery.isError ? '未就绪' : readyQuery.data ? '已就绪' : '探测中'}
            </Tag>
          </Descriptions.Item>
        </Descriptions>
      </Card>
    </div>
  );
}
