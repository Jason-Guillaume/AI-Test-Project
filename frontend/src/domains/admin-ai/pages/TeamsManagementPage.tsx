/**
 * Agent 团队全生命周期治理页（/admin/teams 及项目设置页嵌入复用）：
 * 支持新建/编辑团队、复制、启停、配置校验、版本发布与历史回滚、受控删除。
 */
import {
  CheckCircleOutlined,
  CopyOutlined,
  DeleteOutlined,
  EditOutlined,
  HistoryOutlined,
  PlusOutlined,
} from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Card, Modal, Popconfirm, Select, Space, Switch, Table, Tag, Typography } from 'antd';
import { useState } from 'react';
import { adminAiApi } from '../api/adminAiApi';
import { teamsApi, type AgentTeamOut, type AgentTeamPayload, type TeamValidateResult } from '../api/teamsApi';
import { ConfigRevisionsDrawer } from '../components/ConfigRevisionsDrawer';
import { TeamEditorModal } from '../components/TeamEditorModal';
import { getErrorMessage } from '@/shared/api/httpClient';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function TeamsManagementPage({ embeddedProjectId }: { embeddedProjectId?: number }) {
  const { projects, projectId, currentProject, setProjectId } = useWorkspace();
  const activePid = embeddedProjectId ?? projectId ?? projects[0]?.id ?? 0;
  const projectName = projects.find((p) => p.id === activePid)?.name ?? currentProject?.name ?? '';

  if (!activePid) return <ProjectRequiredState />;
  return (
    <TeamsManagementBody
      projectId={activePid}
      projectName={projectName}
      embedded={Boolean(embeddedProjectId)}
      projects={projects}
      onProjectChange={setProjectId}
    />
  );
}

function TeamsManagementBody({
  projectId,
  projectName,
  embedded,
  projects,
  onProjectChange,
}: {
  projectId: number;
  projectName: string;
  embedded: boolean;
  projects: Array<{ id: number; name: string; key: string }>;
  onProjectChange: (id: number) => void;
}) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();

  const [editorOpen, setEditorOpen] = useState(false);
  const [editingTeam, setEditingTeam] = useState<AgentTeamOut | null>(null);
  const [revisionTeam, setRevisionTeam] = useState<AgentTeamOut | null>(null);
  const [validateResult, setValidateResult] = useState<{ team: AgentTeamOut; res: TeamValidateResult } | null>(null);

  const teamsQuery = useQuery({
    queryKey: ['project', projectId, 'agent-teams'],
    queryFn: () => teamsApi.listTeams(projectId),
    enabled: Boolean(projectId),
  });

  const agentsQuery = useQuery({
    queryKey: ['project', projectId, 'team-agents-pool'],
    queryFn: () => adminAiApi.listAgents(projectId),
    enabled: Boolean(projectId),
  });

  const refreshTeams = () => void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'agent-teams'] });

  const saveMutation = useMutation({
    mutationFn: (payload: AgentTeamPayload) =>
      editingTeam ? teamsApi.updateTeam(projectId, editingTeam.id, payload) : teamsApi.createTeam(projectId, payload),
    onSuccess: () => {
      message.success(editingTeam ? 'Agent 团队已更新并归档新版本' : 'Agent 团队已创建');
      setEditorOpen(false);
      setEditingTeam(null);
      refreshTeams();
    },
    onError: (err) => message.error(getErrorMessage(err, '保存团队失败')),
  });

  const copyMutation = useMutation({
    mutationFn: (teamId: number) => teamsApi.copyTeam(projectId, teamId),
    onSuccess: (team) => {
      message.success(`已复制团队：${team.name}`);
      refreshTeams();
    },
    onError: (err) => message.error(getErrorMessage(err, '复制团队失败')),
  });

  const toggleMutation = useMutation({
    mutationFn: ({ id, enabled }: { id: number; enabled: boolean }) => teamsApi.toggleTeam(projectId, id, enabled),
    onSuccess: () => {
      message.success('团队启停状态已更新');
      refreshTeams();
    },
    onError: (err) => message.error(getErrorMessage(err, '切换状态失败')),
  });

  const validateMutation = useMutation({
    mutationFn: async (team: AgentTeamOut) => ({ team, res: await teamsApi.validateTeam(projectId, team.id) }),
    onSuccess: (payload) => setValidateResult(payload),
    onError: (err) => message.error(getErrorMessage(err, '校验团队配置失败')),
  });

  const deleteMutation = useMutation({
    mutationFn: (teamId: number) => teamsApi.deleteTeam(projectId, teamId),
    onSuccess: () => {
      message.success('团队已受控删除');
      refreshTeams();
    },
    onError: (err) => message.error(getErrorMessage(err, '删除团队失败')),
  });

  const teams = teamsQuery.data ?? [];

  const openCreate = () => {
    setEditingTeam(null);
    setEditorOpen(true);
  };

  return (
    <div className={embedded ? undefined : 'atp-page-shell'}>
      {embedded ? (
        <div className="atp-toolbar" style={{ marginBottom: 12 }}>
          <Typography.Text type="secondary">
            项目级 Agent 团队编排治理（项目 owner 无需平台管理员权限即可管理）
          </Typography.Text>
          <Button type="primary" size="small" icon={<PlusOutlined />} onClick={openCreate}>
            新建 Agent 团队
          </Button>
        </div>
      ) : (
        <PageHeader
          title="Agent 团队"
          subtitle={`当前项目：${projectName} · 角色模型策略、并发预算上限、校验与不可变版本回滚`}
          extra={
            <Space>
              <Select
                size="small"
                style={{ width: 220 }}
                value={projectId}
                onChange={onProjectChange}
                options={projects.map((p) => ({ value: p.id, label: `${p.name} (${p.key})` }))}
              />
              <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
                新建团队
              </Button>
            </Space>
          }
        />
      )}

      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message="平台强制单层角色模板实例化，禁止 Worker 递归派生子 Worker；任务启动时自动固化团队版本快照。"
      />

      <Card size="small">
        {teamsQuery.isError ? (
          <ErrorState error={teamsQuery.error} onRetry={teamsQuery.refetch} />
        ) : teamsQuery.isPending ? (
          <LoadingState tip="正在加载 Agent 团队..." />
        ) : teams.length === 0 ? (
          <EmptyState description="当前项目暂无 Agent 团队配置" />
        ) : (
          <Table<AgentTeamOut>
            size="small"
            rowKey="id"
            pagination={false}
            dataSource={teams}
            columns={[
              {
                title: '团队名称',
                render: (_, r) => (
                  <Space size={6} wrap>
                    <Typography.Text strong>{r.name}</Typography.Text>
                    {r.is_default ? <Tag color="blue">默认</Tag> : null}
                    <Tag>v{r.version}</Tag>
                  </Space>
                ),
              },
              {
                title: '并发 / 节点 / 返修',
                width: 170,
                render: (_, r) => `${r.max_concurrency} 并发 · ${r.max_nodes} 节点 · ${r.max_rework_rounds} 轮`,
              },
              {
                title: '预算与超时',
                width: 200,
                render: (_, r) => `${r.token_budget.toLocaleString()} tok / $${r.cost_budget_usd} / ${r.timeout_seconds}s`,
              },
              {
                title: '启用',
                width: 75,
                render: (_, r) => (
                  <Switch
                    size="small"
                    checked={r.enabled}
                    loading={toggleMutation.isPending}
                    onChange={(enabled) => toggleMutation.mutate({ id: r.id, enabled })}
                  />
                ),
              },
              {
                title: '操作',
                width: 310,
                render: (_, r) => (
                  <Space size={2} wrap>
                    <Button size="small" type="link" icon={<EditOutlined />} onClick={() => { setEditingTeam(r); setEditorOpen(true); }}>
                      编辑
                    </Button>
                    <Button size="small" type="link" icon={<CopyOutlined />} onClick={() => copyMutation.mutate(r.id)}>
                      复制
                    </Button>
                    <Button size="small" type="link" icon={<CheckCircleOutlined />} onClick={() => validateMutation.mutate(r)}>
                      校验
                    </Button>
                    <Button size="small" type="link" icon={<HistoryOutlined />} onClick={() => setRevisionTeam(r)}>
                      版本
                    </Button>
                    <Popconfirm title={`确认删除团队「${r.name}」？`} onConfirm={() => deleteMutation.mutate(r.id)}>
                      <Button size="small" type="link" danger icon={<DeleteOutlined />}>
                        删除
                      </Button>
                    </Popconfirm>
                  </Space>
                ),
              },
            ]}
          />
        )}
      </Card>

      <TeamEditorModal
        open={editorOpen}
        editingTeam={editingTeam}
        agents={agentsQuery.data ?? []}
        loading={saveMutation.isPending}
        onCancel={() => {
          setEditorOpen(false);
          setEditingTeam(null);
        }}
        onSubmit={(payload) => saveMutation.mutate(payload)}
      />

      <ConfigRevisionsDrawer
        open={Boolean(revisionTeam)}
        title={`团队版本管理 · ${revisionTeam?.name ?? ''}`}
        queryKey={['project', projectId, 'team-revisions', revisionTeam?.id]}
        fetchRevisions={() => teamsApi.listTeamRevisions(projectId, revisionTeam!.id)}
        onPublish={(note) => teamsApi.publishTeamRevision(projectId, revisionTeam!.id, note)}
        onRollback={(ver) => teamsApi.rollbackTeam(projectId, revisionTeam!.id, ver)}
        onSuccessRefresh={refreshTeams}
        onClose={() => setRevisionTeam(null)}
      />

      <Modal
        title={`团队配置校验 · ${validateResult?.team.name ?? ''}`}
        open={Boolean(validateResult)}
        onCancel={() => setValidateResult(null)}
        footer={<Button type="primary" onClick={() => setValidateResult(null)}>知道了</Button>}
      >
        {validateResult ? (
          <Space direction="vertical" className="atp-full-width" size={10}>
            <Alert
              type={validateResult.res.valid ? 'success' : 'error'}
              showIcon
              message={validateResult.res.valid ? '配置校验通过，可用于协作任务编排' : '配置校验未通过，请修复以下问题'}
            />
            {validateResult.res.errors.map((err, i) => <Alert key={`e-${i}`} type="error" message={err} />)}
            {validateResult.res.warnings.map((w, i) => <Alert key={`w-${i}`} type="warning" message={w} />)}
          </Space>
        ) : null}
      </Modal>
    </div>
  );
}
