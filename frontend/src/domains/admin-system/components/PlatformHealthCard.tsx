/**
 * 平台可测量运行健康卡片：真实展示数据库、Redis、RQ 队列深度、Worker 心跳与调度锁状态；
 * 严格区分“不可用 / 未知”与“0 / 正常”，绝不伪装健康态。
 */
import { Card, Descriptions, Space, Tag, Typography } from 'antd';
import { Link } from 'react-router-dom';
import type { PlatformDashboardData, PlatformHealthItem } from '@/domains/admin-system/api/adminSystemApi';
import { formatDateTime } from '@/shared/lib/formatters';

function renderHealthTag(item?: PlatformHealthItem, extraText?: string) {
  if (!item) return <Tag color="default">未知（未探测）</Tag>;
  if (item.status === 'ok') {
    return (
      <Space size={6}>
        <Tag color="success">正常</Tag>
        {extraText ? <Typography.Text type="secondary">{extraText}</Typography.Text> : null}
      </Space>
    );
  }
  if (item.status === 'unavailable') {
    return (
      <Space size={6}>
        <Tag color="warning">不可用</Tag>
        {item.detail ? <Typography.Text type="secondary">{item.detail}</Typography.Text> : null}
      </Space>
    );
  }
  if (item.status === 'error') {
    return (
      <Space size={6}>
        <Tag color="error">异常</Tag>
        {item.detail ? <Typography.Text type="secondary">{item.detail}</Typography.Text> : null}
      </Space>
    );
  }
  return <Tag color="default">未知</Tag>;
}

interface PlatformHealthCardProps {
  health?: PlatformDashboardData['health'];
  probeHealth?: { status: string };
  probeHealthError?: boolean;
  probeReadiness?: { status: string };
  probeReadinessError?: boolean;
  projectCount?: number;
}

export function PlatformHealthCard({
  health,
  probeHealth,
  probeHealthError,
  probeReadiness,
  probeReadinessError,
  projectCount,
}: PlatformHealthCardProps) {
  const workerExtra =
    health?.workers?.status === 'ok'
      ? `${health.workers.count ?? 0} 个在线${health.workers.last_heartbeat ? ` · 心跳 ${formatDateTime(health.workers.last_heartbeat)}` : ''}`
      : undefined;
  const schedulerExtra =
    health?.scheduler?.status === 'ok' && health.scheduler.leader_lock_ttl_seconds
      ? `主锁剩余 TTL ${health.scheduler.leader_lock_ttl_seconds}s`
      : undefined;

  return (
    <Card size="small" title="平台可测量运行健康" extra={<Link to="/admin/settings">系统配置</Link>}>
      <Descriptions column={1} size="small" bordered>
        <Descriptions.Item label="应用探针（/healthz · /readyz）">
          <Space size={6}>
            <Tag color={probeHealthError ? 'error' : probeHealth ? 'success' : 'default'}>
              healthz: {probeHealthError ? '异常' : (probeHealth?.status ?? '检测中')}
            </Tag>
            <Tag color={probeReadinessError ? 'error' : probeReadiness ? 'success' : 'default'}>
              readyz: {probeReadinessError ? '未就绪' : (probeReadiness?.status ?? '检测中')}
            </Tag>
          </Space>
        </Descriptions.Item>
        <Descriptions.Item label="PostgreSQL 数据库">{renderHealthTag(health?.database)}</Descriptions.Item>
        <Descriptions.Item label="Redis 缓存与队列连接">{renderHealthTag(health?.redis)}</Descriptions.Item>
        <Descriptions.Item label="RQ 待执行队列深度">
          {typeof health?.queue_depth === 'number' ? (
            <Typography.Text strong>{health.queue_depth} 个待处理任务</Typography.Text>
          ) : (
            <Tag color="default">未知 / 不可用</Tag>
          )}
        </Descriptions.Item>
        <Descriptions.Item label="RQ Worker 执行节点">{renderHealthTag(health?.workers, workerExtra)}</Descriptions.Item>
        <Descriptions.Item label="定时调度主控心跳">{renderHealthTag(health?.scheduler, schedulerExtra)}</Descriptions.Item>
        {typeof projectCount === 'number' ? (
          <Descriptions.Item label="项目总数（含归档）">{projectCount} 个</Descriptions.Item>
        ) : null}
      </Descriptions>
    </Card>
  );
}
