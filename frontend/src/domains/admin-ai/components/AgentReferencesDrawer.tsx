/**
 * Agent 依赖引用与健康诊断抽屉：展示所属团队、活跃运行统计、模型/Skill/Tool/MCP/知识库直达链接与健康诊断。
 */
import { DeploymentUnitOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Descriptions, Drawer, Space, Tag } from 'antd';
import { useNavigate } from 'react-router-dom';
import { adminAiApi } from '../api/adminAiApi';
import type { AgentConfigOut, AgentSkillOut } from '@/shared/api/types';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';

export function AgentReferencesDrawer({
  projectId,
  agent,
  skills,
  onClose,
}: {
  projectId: number;
  agent: AgentConfigOut | null;
  skills: AgentSkillOut[];
  onClose: () => void;
}) {
  const navigate = useNavigate();

  const refsQuery = useQuery({
    queryKey: ['admin', 'agent-references', projectId, agent?.id],
    queryFn: () => adminAiApi.getAgentReferences(projectId, agent!.id),
    enabled: Boolean(projectId && agent),
  });

  const skillIdBySlug = new Map(skills.map((s) => [s.slug, s.id]));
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
          <span>Agent 依赖引用与健康诊断 · {agent?.name ?? ''}</span>
          {data ? (
            <Tag color={data.diagnostics.healthy ? 'green' : 'red'}>
              {data.diagnostics.healthy ? '配置健康' : '存在异常'}
            </Tag>
          ) : null}
        </Space>
      }
      open={Boolean(agent)}
      onClose={onClose}
      width="min(760px, 100vw)"
      destroyOnHidden
    >
      {refsQuery.isPending ? (
        <LoadingState tip="正在分析 Agent 依赖关系与健康诊断..." />
      ) : refsQuery.isError ? (
        <ErrorState error={refsQuery.error} onRetry={refsQuery.refetch} />
      ) : data && agent ? (
        <Space direction="vertical" className="atp-full-width" size={12}>
          {data.diagnostics.errors.map((err, i) => <Alert key={`e-${i}`} type="error" showIcon message={err} />)}
          {data.diagnostics.warnings.map((w, i) => <Alert key={`w-${i}`} type="warning" showIcon message={w} />)}
          {data.diagnostics.healthy && data.diagnostics.warnings.length === 0 ? (
            <Alert type="success" showIcon message="该 Agent 关联的模型、Skill、工具与 MCP 配置均健康可用。" />
          ) : null}

          <Descriptions bordered size="small" column={2} title="运行与上游团队引用">
            <Descriptions.Item label="引用团队数">{data.teams.count}</Descriptions.Item>
            <Descriptions.Item label="可删除状态">
              <Tag color={data.can_delete ? 'green' : 'red'}>{data.can_delete ? '可安全删除' : '存在阻断依赖'}</Tag>
            </Descriptions.Item>
            <Descriptions.Item label="活跃会话 / 总会话">
              {data.active_sessions_count} / {data.total_sessions_count}
            </Descriptions.Item>
            <Descriptions.Item label="活跃 Worker 执行">{data.active_worker_runs_count}</Descriptions.Item>
            <Descriptions.Item label="所属团队" span={2}>
              {data.teams.items.length ? (
                <Space wrap>
                  {data.teams.items.map((t) => (
                    <Button key={t.id} size="small" type="link" onClick={() => goTo('/admin/teams')}>
                      {t.name} ({t.roles.join(',')})
                    </Button>
                  ))}
                </Space>
              ) : '暂未被任何团队引用'}
            </Descriptions.Item>
          </Descriptions>

          <Descriptions bordered size="small" column={1} title="下游资源直达链接与状态">
            <Descriptions.Item label="主模型 / 降级模型">
              <Space wrap>
                {data.diagnostics.models.default_model ? (
                  <Button size="small" type="link" onClick={() => goTo(`/admin/models?resource=${data.diagnostics.models.default_model!.id}`)}>
                    主：{data.diagnostics.models.default_model.name || `#${data.diagnostics.models.default_model.id}`} ({data.diagnostics.models.default_model.last_health_status ?? (data.diagnostics.models.default_model.is_active ? 'active' : 'inactive')})
                  </Button>
                ) : <Tag>主模型按组织默认路由</Tag>}
                {data.diagnostics.models.fallback_model ? (
                  <Button size="small" type="link" onClick={() => goTo(`/admin/models?resource=${data.diagnostics.models.fallback_model!.id}`)}>
                    降级：{data.diagnostics.models.fallback_model.name || `#${data.diagnostics.models.fallback_model.id}`}
                  </Button>
                ) : null}
              </Space>
            </Descriptions.Item>
            <Descriptions.Item label={`绑定 Skills (${data.diagnostics.skills.bound.length})`}>
              {data.diagnostics.skills.bound.length ? (
                <Space wrap>
                  {data.diagnostics.skills.bound.map((slug) => {
                    const sid = skillIdBySlug.get(slug);
                    return sid ? (
                      <Button key={slug} size="small" type="link" onClick={() => goTo(`/admin/skills?resource=${sid}`)}>{slug}</Button>
                    ) : <Tag key={slug} color="red">{slug} (缺失)</Tag>;
                  })}
                </Space>
              ) : '按会话动态加载'}
            </Descriptions.Item>
            <Descriptions.Item label={`绑定平台工具 (${data.diagnostics.tools.bound.length})`}>
              {data.diagnostics.tools.bound.length ? (
                <Space wrap>
                  {data.diagnostics.tools.bound.map((name) => (
                    <Button key={name} size="small" type="link" onClick={() => goTo(`/admin/tools?resource=${encodeURIComponent(name)}`)}>{name}</Button>
                  ))}
                </Space>
              ) : '按角色默认策略'}
            </Descriptions.Item>
            <Descriptions.Item label={`绑定 MCP (${data.diagnostics.mcp_servers.bound.length})`}>
              {data.diagnostics.mcp_servers.bound.length ? (
                <Space wrap>
                  {data.diagnostics.mcp_servers.bound.map((mid) => (
                    <Button key={mid} size="small" type="link" onClick={() => goTo(`/admin/mcp?resource=${mid}`)}>MCP #{mid}</Button>
                  ))}
                </Space>
              ) : '无'}
            </Descriptions.Item>
            <Descriptions.Item label={`绑定知识库 (${(agent.knowledge_base_ids ?? []).length})`}>
              {(agent.knowledge_base_ids ?? []).length ? (
                <Button size="small" type="link" onClick={() => goTo('/workspace/knowledge')}>
                  查看关联知识库 ({(agent.knowledge_base_ids ?? []).map((id) => `#${id}`).join(', ')})
                </Button>
              ) : '无'}
            </Descriptions.Item>
          </Descriptions>
        </Space>
      ) : null}
    </Drawer>
  );
}
