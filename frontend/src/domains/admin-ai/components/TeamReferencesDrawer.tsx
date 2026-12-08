/**
 * Agent Team 依赖引用与角色模型链健康诊断抽屉：展示角色模型链、引用 Agent/知识库、活跃任务直达链接与健康状态。
 */
import { DeploymentUnitOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Descriptions, Drawer, Space, Table, Tag } from 'antd';
import { useNavigate } from 'react-router-dom';
import { teamsApi, type AgentTeamOut } from '../api/teamsApi';
import type { AgentConfigOut } from '@/shared/api/types';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';

export function TeamReferencesDrawer({
  projectId,
  team,
  agents,
  onClose,
}: {
  projectId: number;
  team: AgentTeamOut | null;
  agents: AgentConfigOut[];
  onClose: () => void;
}) {
  const navigate = useNavigate();

  const refsQuery = useQuery({
    queryKey: ['admin', 'team-references', projectId, team?.id],
    queryFn: () => teamsApi.getTeamReferences(projectId, team!.id),
    enabled: Boolean(projectId && team),
  });

  const agentMap = new Map(agents.map((a) => [a.id, a]));
  const data = refsQuery.data;

  const goTo = (path: string) => {
    onClose();
    navigate(path);
  };

  return (
    <Drawer
      title={
        <Space>
          <DeploymentUnitOutlined />
          <span>Team 依赖引用与模型链诊断 · {team?.name ?? ''}</span>
          {data ? (
            <Tag color={data.diagnostics.healthy ? 'green' : 'red'}>
              {data.diagnostics.healthy ? '配置健康' : '存在异常'}
            </Tag>
          ) : null}
        </Space>
      }
      open={Boolean(team)}
      onClose={onClose}
      width="min(780px, 100vw)"
      destroyOnHidden
    >
      {refsQuery.isPending ? (
        <LoadingState tip="正在加载团队引用与模型链诊断..." />
      ) : refsQuery.isError ? (
        <ErrorState error={refsQuery.error} onRetry={refsQuery.refetch} />
      ) : data && team ? (
        <Space direction="vertical" className="atp-full-width" size={12}>
          {data.diagnostics.errors.map((err, i) => <Alert key={`e-${i}`} type="error" showIcon message={err} />)}
          {data.diagnostics.warnings.map((w, i) => <Alert key={`w-${i}`} type="warning" showIcon message={w} />)}
          {data.diagnostics.healthy && data.diagnostics.warnings.length === 0 ? (
            <Alert type="success" showIcon message="团队角色模板、模型路由链与知识库配置均健康。" />
          ) : null}

          <Descriptions bordered size="small" column={2} title="任务与会话影响">
            <Descriptions.Item label="活跃协作任务">{data.active_tasks.count}</Descriptions.Item>
            <Descriptions.Item label="累计任务 / 会话">{data.total_tasks_count} / {data.sessions_count}</Descriptions.Item>
            <Descriptions.Item label="可安全删除">
              <Tag color={data.can_delete ? 'green' : 'red'}>{data.can_delete ? '是' : '存在活跃任务阻断'}</Tag>
            </Descriptions.Item>
            <Descriptions.Item label="绑定 Agent 数量">{data.diagnostics.bound_agents_count}</Descriptions.Item>
          </Descriptions>

          <Descriptions bordered size="small" column={1} title="角色模型解析链与直达链接">
            {(['supervisor', 'planner', 'reviewer', 'worker'] as const).map((role) => {
              const chain = data.diagnostics.role_model_chains[role] ?? [];
              return (
                <Descriptions.Item key={role} label={`${role} 模型链`}>
                  {chain.length ? (
                    <Space wrap>
                      {chain.map((m) => (
                        <Button key={m.id} size="small" type="link" onClick={() => goTo(`/admin/models?resource=${m.id}`)}>
                          {m.name} ({m.model_id}) [{m.last_health_status}]
                        </Button>
                      ))}
                    </Space>
                  ) : <Tag color="red">未解析到可用模型</Tag>}
                </Descriptions.Item>
              );
            })}
            <Descriptions.Item label="绑定角色 Agent">
              <Space wrap>
                {[
                  { label: 'Supervisor', id: team.supervisor_agent_id },
                  { label: 'Planner', id: team.planner_agent_id },
                  { label: 'Reviewer', id: team.reviewer_agent_id },
                  ...(team.worker_agent_ids ?? []).map((id) => ({ label: 'Worker', id })),
                ]
                  .filter((x): x is { label: string; id: number } => typeof x.id === 'number')
                  .map((item, idx) => (
                    <Button key={`${item.label}-${item.id}-${idx}`} size="small" type="link" onClick={() => goTo(`/admin/agents?resource=${item.id}`)}>
                      {item.label}: {agentMap.get(item.id)?.name ?? `#${item.id}`}
                    </Button>
                  ))}
              </Space>
            </Descriptions.Item>
            <Descriptions.Item label={`绑定知识库 (${(team.knowledge_base_ids ?? []).length})`}>
              {(team.knowledge_base_ids ?? []).length ? (
                <Button size="small" type="link" onClick={() => goTo('/workspace/knowledge')}>
                  前往项目知识库 ({(team.knowledge_base_ids ?? []).map((id) => `#${id}`).join(', ')})
                </Button>
              ) : '无'}
            </Descriptions.Item>
          </Descriptions>

          <div>
            <div style={{ fontWeight: 600, marginBottom: 8 }}>当前活跃关联任务</div>
            {data.active_tasks.items.length === 0 ? (
              <EmptyState description="当前无进行中的协作任务" />
            ) : (
              <Table
                size="small"
                rowKey="id"
                pagination={false}
                dataSource={data.active_tasks.items}
                columns={[
                  { title: '任务 ID', dataIndex: 'id', width: 90, render: (v: number) => `#${v}` },
                  { title: '任务标题', dataIndex: 'title', ellipsis: true },
                  { title: '阶段', dataIndex: 'phase', width: 110, render: (v: string) => <Tag>{v}</Tag> },
                  { title: '状态', dataIndex: 'status', width: 100, render: (v: string) => <StatusTag value={v} /> },
                  {
                    title: '跳转',
                    width: 90,
                    render: (_, r) => (
                      <Button size="small" type="link" onClick={() => goTo(`/workspace/ai/workbench/${r.id}`)}>工作台</Button>
                    ),
                  },
                ]}
              />
            )}
          </div>
        </Space>
      ) : null}
    </Drawer>
  );
}
