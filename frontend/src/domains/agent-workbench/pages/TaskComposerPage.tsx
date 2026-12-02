/**
 * AI 工作台任务发起首页（/workspace/ai/new）：
 * - 对接真实 superagentApi.createTask（支持 execute / plan_first / direct 模式、团队与预算策略）；
 * - 支持快捷模板、挂载项目真实资产上下文（接口 / 用例 / 知识库文档）与近期运行中任务快速跳转；
 * - 创建后直接跳转 /workspace/ai/workbench/${res.task.id}。
 */
import { LinkOutlined, RobotOutlined, SendOutlined, SettingOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Card, Col, Collapse, Input, InputNumber, Row, Segmented, Select, Space, Table, Tag, Typography } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { superagentApi, type SuperAgentTask, type TaskMode } from '../api/superagentApi';
import type { TaskModelRole } from '../api/superagentTypes';
import { TaskRoleModels } from '../components/TaskRoleModels';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { usePageContext, type ContextReferenceItem } from '@/shared/context/PageContext';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

const TEMPLATES = [
  { title: '生成测试用例', desc: '基于需求、接口、知识库与历史资产生成幂等/权限/边界用例草稿', prompt: '根据当前项目接口、需求、知识库与历史用例，补齐权限、幂等、异常与边界测试用例草稿。' },
  { title: '接口覆盖分析', desc: '识别接口契约、参数校验、权限与状态流转缺口', prompt: '分析当前项目核心接口的契约完整性、边界值、权限校验与幂等覆盖缺口。' },
  { title: '自动化脚本开发', desc: '编写并调试接口/UI 自动化脚本，生成差异供人工审查入库', prompt: '针对当前项目核心接口编写 pytest 自动化测试脚本草稿，补充清晰状态码与业务字段断言。' },
  { title: '缺陷根因分析', desc: '结合真实执行日志、测试结果与知识库定位失败原因', prompt: '结合近期失败测试运行记录与日志，完成失败聚类分析并输出缺陷草稿。' },
];

interface AssetBrief {
  id: number; name?: string; title?: string; method?: string; path?: string; version?: number; current_version?: number; updated_at?: string;
}

export function TaskComposerPage() {
  const { projectId, currentProject } = useWorkspace();
  if (!projectId || !currentProject) return <ProjectRequiredState />;
  return <TaskComposerBody projectId={projectId} projectName={currentProject.name} organizationId={currentProject.organization_id} />;
}

function TaskComposerBody({ projectId, projectName, organizationId }: { projectId: number; projectName: string; organizationId: number }) {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const { context, addExtraRef, removeExtraRef, clearExtraRefs, setActiveTaskId } = usePageContext();

  const [goal, setGoal] = useState('');
  const [mode, setMode] = useState<TaskMode>('auto');
  const [teamId, setTeamId] = useState<number>();
  const [roleModelIds, setRoleModelIds] = useState<Partial<Record<TaskModelRole, number>>>({});
  const [maxConcurrency, setMaxConcurrency] = useState(3);
  const [tokenBudget, setTokenBudget] = useState(120000);
  const [costBudgetUsd, setCostBudgetUsd] = useState(5);
  const [timeoutSeconds, setTimeoutSeconds] = useState(1800);
  const [assetType, setAssetType] = useState<'api_definition' | 'test_case' | 'knowledge_base' | 'knowledge_document'>('api_definition');
  const [submitting, setSubmitting] = useState(false);

  const teamsQuery = useQuery({ queryKey: ['superagent', projectId, 'teams'], queryFn: () => superagentApi.listTeams(projectId) });
  const recentTasksQuery = useQuery({ queryKey: ['superagent', projectId, 'recent-tasks'], queryFn: () => superagentApi.listTasks(projectId, { limit: 12 }) });
  const modelsQuery = useQuery({
    queryKey: ['task-role-models', organizationId],
    queryFn: () => httpClient.get<Array<{ id: number; name: string; model_id: string; is_active: boolean; supports_structured_output: boolean }>>(
      `/organizations/${organizationId}/models`, { params: { model_kind: 'chat' } },
    ).then((result) => result.data),
  });
  const assetsQuery = useQuery({
    queryKey: ['superagent', projectId, 'composer-assets', assetType],
    queryFn: async (): Promise<AssetBrief[]> => {
      if (assetType === 'api_definition') {
        const resp = await httpClient.get<{ items: AssetBrief[] }>(`/projects/${projectId}/apis`, { params: { page: 1, page_size: 40 } });
        return resp.data.items ?? [];
      }
      if (assetType === 'test_case') {
        const resp = await httpClient.get<{ items: AssetBrief[] }>(`/projects/${projectId}/test-cases`, { params: { page: 1, page_size: 40 } });
        return resp.data.items ?? [];
      }
      const kind = assetType === 'knowledge_base' ? 'bases' : 'documents';
      return (await httpClient.get<AssetBrief[]>(`/projects/${projectId}/knowledge/${kind}`)).data ?? [];
    },
  });

  const enabledTeams = (teamsQuery.data ?? []).filter((t) => t.enabled);
  const effectiveTeamId = teamId ?? enabledTeams.find((t) => t.is_default)?.id ?? enabledTeams[0]?.id;

  function attachAsset(assetId: number) {
    const found = (assetsQuery.data ?? []).find((a) => a.id === assetId);
    if (!found) return;
    const label = assetType === 'api_definition'
      ? `[接口] ${found.method ?? ''} ${found.name ?? found.path ?? `#${found.id}`}`
      : assetType === 'test_case'
        ? `[用例] #${found.id} ${found.title ?? ''}`
        : `[知识] #${found.id} ${found.title ?? found.name ?? ''}`;
    const ref: ContextReferenceItem = {
      key: `${assetType}:${found.id}`,
      resource_type: assetType,
      resource_id: found.id,
      label: label.trim(),
      revision: assetType === 'knowledge_base' ? undefined : found.version ?? found.current_version,
    };
    addExtraRef(ref);
  }

  async function handleSubmit() {
    const trimmed = goal.trim();
    if (!trimmed) return;
    setSubmitting(true);
    try {
      const res = await superagentApi.createTask(projectId, {
        title: trimmed.slice(0, 80),
        goal: trimmed,
        mode,
        team_id: effectiveTeamId ?? null,
        role_model_ids: roleModelIds,
        max_concurrency: maxConcurrency,
        token_budget: tokenBudget,
        cost_budget_usd: costBudgetUsd,
        timeout_seconds: timeoutSeconds,
        page_context: { ...context },
      });
      setActiveTaskId(res.task.id);
      message.success(`任务 #${res.task.id} 已创建（当前阶段：${res.task.phase}）`);
      navigate(`/workspace/ai/workbench/${res.task.id}`);
    } catch (cause) {
      message.error(getErrorMessage(cause));
    } finally {
      setSubmitting(false);
    }
  }

  const recentTasks = recentTasksQuery.data ?? [];
  const runningCount = recentTasks.filter((t) => ['planning', 'running', 'waiting_input', 'waiting_approval', 'pause_requested'].includes(t.phase)).length;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="发起 SuperAgent 协作任务"
        subtitle={`当前项目：${projectName} · 统一对接版本化 DAG 编排、独立 Reviewer 复审与幂等入库`}
        extra={(
          <Space>
            <Button onClick={() => navigate('/workspace/ai/tasks')}>我的任务</Button>
            <Button onClick={() => navigate('/workspace/ai/inbox')}>待处理事项</Button>
            <Button onClick={() => navigate('/workspace/ai/workbench')}>打开协作工作台</Button>
          </Space>
        )}
      />

      <Card style={{ maxWidth: 980, width: '100%', marginInline: 'auto' }}>
        <Space direction="vertical" size={14} className="atp-full-width">
          <Space align="center" size={10}>
            <span className="atp-brand-icon"><RobotOutlined /></span>
            <div>
              <Typography.Title level={4} style={{ margin: 0 }}>描述你的测试研发目标</Typography.Title>
              <Typography.Text type="secondary">默认按目标自动路由；手动模式仍可切换为执行、先规划或直聊。</Typography.Text>
            </div>
          </Space>

          <Space wrap style={{ justifyContent: 'space-between', width: '100%' }}>
            <Segmented
              value={mode}
              onChange={(val) => setMode(val as TaskMode)}
              options={[
                { label: '自动路由 (auto)', value: 'auto' },
                { label: '直接执行 (execute)', value: 'execute' },
                { label: '先规划 (plan_first)', value: 'plan_first' },
                { label: '直聊 (direct)', value: 'direct' },
              ]}
            />
            {enabledTeams.length > 0 ? (
              <Select
                size="small" aria-label="选择协作团队" style={{ width: 210 }}
                value={effectiveTeamId} onChange={setTeamId}
                options={enabledTeams.map((t) => ({ value: t.id, label: `${t.name}${t.is_default ? ' (默认)' : ''}` }))}
              />
            ) : null}
          </Space>

          <Input.TextArea
            aria-label="任务目标"
            placeholder="例如：根据订单接口和历史用例，补齐权限、幂等和异常边界测试场景草稿…"
            autoSize={{ minRows: 4, maxRows: 8 }}
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
          />

          <Card size="small" style={{ background: 'var(--atp-subtle)' }} title="挂载项目资产上下文（服务端二次鉴权）">
            <Space direction="vertical" size={8} className="atp-full-width">
              <Space wrap size={8}>
                <Select
                  size="small" style={{ width: 132 }} value={assetType}
                  onChange={(v) => setAssetType(v)}
                  options={[
                    { value: 'api_definition', label: '接口定义' },
                    { value: 'test_case', label: '测试用例' },
                    { value: 'knowledge_base', label: '知识库' },
                    { value: 'knowledge_document', label: '知识库文档' },
                  ]}
                />
                <Select
                  size="small" showSearch optionFilterProp="label" style={{ width: 320 }}
                  placeholder="选择项目真实资产添加到任务上下文"
                  loading={assetsQuery.isPending}
                  value={undefined}
                  onChange={(id: number) => attachAsset(id)}
                  options={(assetsQuery.data ?? []).map((a) => ({
                    value: a.id,
                    label: `#${a.id} ${a.method ? `${a.method} ` : ''}${a.name ?? a.title ?? a.path ?? ''}`,
                  }))}
                />
                {context.extra_refs.length > 0 ? (
                  <Button size="small" type="link" onClick={clearExtraRefs}>清空引用</Button>
                ) : null}
              </Space>
              <Space wrap size={6}>
                <Tag color="cyan">当前项目：{projectName}</Tag>
                {context.resource_type ? <Tag color="blue">来源页：{context.resource_type} ({context.selected_resource_ids.length || context.resource_ids.length})</Tag> : null}
                {context.extra_refs.map((ref) => (
                  <Tag key={ref.key} closable onClose={() => removeExtraRef(ref.key)}>{ref.label}</Tag>
                ))}
              </Space>
            </Space>
          </Card>

          <Space style={{ justifyContent: 'space-between', width: '100%' }} wrap>
            <Space wrap>
              <Tag>并发上限：{maxConcurrency}</Tag>
              <Tag>Token 预算：{tokenBudget.toLocaleString()}</Tag>
              <Tag>成本上限：${costBudgetUsd}</Tag>
            </Space>
            <Button
              type="primary" icon={<SendOutlined />} loading={submitting}
              disabled={!goal.trim()} onClick={() => void handleSubmit()}
            >
              发起 SuperAgent 任务
            </Button>
          </Space>

          <Collapse
            ghost size="small"
            items={[{
              key: 'advanced',
              label: <Space size={4}><SettingOutlined /><span>模型、预算与并发</span></Space>,
              children: (
                <Space wrap size={16}>
                  <TaskRoleModels
                    roles={roleModelIds} onChange={setRoleModelIds} loading={modelsQuery.isPending}
                    options={(modelsQuery.data ?? []).filter((entry) => entry.is_active && entry.supports_structured_output)
                      .map((entry) => ({ value: entry.id, label: `${entry.name} · ${entry.model_id}` }))}
                  />
                  <Space size={6}><Typography.Text type="secondary">并发上限</Typography.Text><InputNumber min={1} max={16} value={maxConcurrency} onChange={(v) => setMaxConcurrency(v ?? 3)} /></Space>
                  <Space size={6}><Typography.Text type="secondary">Token 预算</Typography.Text><InputNumber min={4096} max={2000000} step={8000} value={tokenBudget} onChange={(v) => setTokenBudget(v ?? 120000)} /></Space>
                  <Space size={6}><Typography.Text type="secondary">成本上限($)</Typography.Text><InputNumber min={0} max={1000} step={1} value={costBudgetUsd} onChange={(v) => setCostBudgetUsd(v ?? 5)} /></Space>
                  <Space size={6}><Typography.Text type="secondary">超时(秒)</Typography.Text><InputNumber min={30} max={86400} step={60} value={timeoutSeconds} onChange={(v) => setTimeoutSeconds(v ?? 1800)} /></Space>
                </Space>
              ),
            }]}
          />

          <Row gutter={[12, 12]}>
            {TEMPLATES.map((tpl) => (
              <Col xs={24} md={12} key={tpl.title}>
                <Card size="small" hoverable onClick={() => setGoal(tpl.prompt)} title={tpl.title}>
                  <Typography.Text type="secondary">{tpl.desc}</Typography.Text>
                </Card>
              </Col>
            ))}
          </Row>
        </Space>
      </Card>

      <Card
        size="small"
        style={{ maxWidth: 980, width: '100%', marginInline: 'auto' }}
        title={(
          <Space>
            <span>近期与运行中任务</span>
            {runningCount > 0 ? <Tag color="processing">活跃 {runningCount}</Tag> : null}
          </Space>
        )}
      >
        <Table<SuperAgentTask>
          size="small" rowKey="id" loading={recentTasksQuery.isPending}
          dataSource={recentTasks} pagination={false}
          columns={[
            {
              title: '任务', dataIndex: 'title',
              render: (v: string, row) => (
                <Button type="link" style={{ padding: 0 }} icon={<LinkOutlined />} onClick={() => navigate(`/workspace/ai/workbench/${row.id}`)}>
                  #{row.id} {v}
                </Button>
              ),
            },
            { title: '模式', dataIndex: 'mode', width: 96, render: (v: string) => <Tag>{v}</Tag> },
            { title: '阶段', dataIndex: 'phase', width: 120, render: (v: string) => <StatusTag value={v} /> },
            { title: '计划', dataIndex: 'current_plan_version', width: 76, render: (v: number) => `v${v}` },
            { title: '更新时间', dataIndex: 'updated_at', width: 165, render: (v: string) => formatDateTime(v) },
          ]}
        />
      </Card>
    </div>
  );
}
