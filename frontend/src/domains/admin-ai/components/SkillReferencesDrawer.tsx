/**
 * Skill 引用关系与实际调用历史抽屉：展示绑定 Agent、会话加载统计、工具按需调用次数与最近会话。
 */
import { BarChartOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Descriptions, Drawer, Space, Table, Tag } from 'antd';
import { useNavigate } from 'react-router-dom';
import { adminAiApi } from '../api/adminAiApi';
import type { AgentSkillOut } from '@/shared/api/types';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

export function SkillReferencesDrawer({
  projectId,
  skill,
  onClose,
}: {
  projectId: number;
  skill: AgentSkillOut | null;
  onClose: () => void;
}) {
  const navigate = useNavigate();

  const refsQuery = useQuery({
    queryKey: ['admin', 'skill-references', projectId, skill?.id],
    queryFn: () => adminAiApi.getSkillReferences(projectId, skill!.id),
    enabled: Boolean(projectId && skill),
  });

  const data = refsQuery.data;

  return (
    <Drawer
      title={
        <Space>
          <BarChartOutlined />
          <span>Skill 引用与实际用量 · {skill?.name ?? ''}</span>
        </Space>
      }
      open={Boolean(skill)}
      onClose={onClose}
      width="min(760px, 100vw)"
      destroyOnHidden
    >
      {refsQuery.isPending ? (
        <LoadingState tip="正在加载 Skill 引用与调用统计..." />
      ) : refsQuery.isError ? (
        <ErrorState error={refsQuery.error} onRetry={refsQuery.refetch} />
      ) : data ? (
        <Space direction="vertical" className="atp-full-width" size={14}>
          <Descriptions bordered size="small" column={2} title="引用与真实调用汇总">
            <Descriptions.Item label="Skill Slug"><Tag>{data.slug}</Tag></Descriptions.Item>
            <Descriptions.Item label="当前版本">v{data.version}</Descriptions.Item>
            <Descriptions.Item label="绑定 Agent 数量">{data.agents.count}</Descriptions.Item>
            <Descriptions.Item label="可安全直接删除">
              <Tag color={data.can_delete ? 'green' : 'orange'}>{data.can_delete ? '是' : '存在启用 Agent 引用'}</Tag>
            </Descriptions.Item>
            <Descriptions.Item label="会话加载次数">{data.usage_summary.sessions_loaded_count}</Descriptions.Item>
            <Descriptions.Item label="按需工具调用次数">{data.usage_summary.tool_invocation_count}</Descriptions.Item>
            <Descriptions.Item label="已归档版本数">{data.usage_summary.revision_count}</Descriptions.Item>
            <Descriptions.Item label="最近使用时间">
              {formatDateTime(data.usage_summary.last_used_at, '尚无调用记录')}
            </Descriptions.Item>
            <Descriptions.Item label="关联 Agent 列表" span={2}>
              {data.agents.items.length ? (
                <Space wrap>
                  {data.agents.items.map((a) => (
                    <Button
                      key={a.id}
                      size="small"
                      type="link"
                      onClick={() => {
                        onClose();
                        navigate(`/admin/agents?resource=${a.id}`);
                      }}
                    >
                      {a.name} ({a.enabled ? '启用' : '停用'})
                    </Button>
                  ))}
                </Space>
              ) : '暂无 Agent 显式绑定'}
            </Descriptions.Item>
          </Descriptions>

          <div>
            <div style={{ fontWeight: 600, marginBottom: 8 }}>最近加载此 Skill 的会话记录</div>
            {data.usage_summary.recent_sessions.length === 0 ? (
              <EmptyState description="暂无最近会话加载记录" />
            ) : (
              <Table
                size="small"
                rowKey="id"
                pagination={false}
                dataSource={data.usage_summary.recent_sessions}
                columns={[
                  { title: '会话 ID', dataIndex: 'id', width: 90, render: (v: number) => `#${v}` },
                  { title: '会话标题', dataIndex: 'title', ellipsis: true },
                  { title: '状态', dataIndex: 'status', width: 110, render: (v: string) => <StatusTag value={v} /> },
                  { title: '更新时间', dataIndex: 'updated_at', width: 165, render: (v: string) => formatDateTime(v) },
                ]}
              />
            )}
          </div>
        </Space>
      ) : null}
    </Drawer>
  );
}
