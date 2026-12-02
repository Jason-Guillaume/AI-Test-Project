/**
 * Agent 团队编排治理页（/admin/teams）：
 * 展示并配置项目级 Supervisor / Planner / Worker 池 / Reviewer 角色路由与预算策略。
 */
import { useQuery } from '@tanstack/react-query';
import { Alert, Card, Descriptions, Space, Table, Tag } from 'antd';
import { adminAiApi } from '../api/adminAiApi';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function TeamsManagementPage() {
  const { projectId, currentProject } = useWorkspace();
  if (!projectId || !currentProject) return <ProjectRequiredState />;
  return <TeamsManagementBody projectId={projectId} projectName={currentProject.name} />;
}

function TeamsManagementBody({ projectId, projectName }: { projectId: number; projectName: string }) {
  const agents = useQuery({
    queryKey: ['admin-teams-agents', projectId],
    queryFn: () => adminAiApi.listAgents(projectId),
  });

  if (agents.isPending) return <LoadingState tip="正在加载 Agent 团队配置…" />;
  if (agents.isError) return <ErrorState error={agents.error} onRetry={agents.refetch} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="Agent 团队"
        subtitle={`当前项目：${projectName} · 角色模型策略、并发上限、预算与单层 Worker 池治理`}
      />
      <Alert
        type="info"
        showIcon
        message="平台强制单层角色模板实例化，禁止 Worker 递归派生子 Worker；每次运行自动固化团队配置快照。"
      />
      <Card size="small" title="默认协作团队策略">
        <Descriptions size="small" column={3}>
          <Descriptions.Item label="Supervisor 策略"><Tag color="cyan">fast_chat</Tag></Descriptions.Item>
          <Descriptions.Item label="Planner 策略"><Tag color="blue">reasoning</Tag></Descriptions.Item>
          <Descriptions.Item label="Reviewer 策略"><Tag color="purple">review</Tag></Descriptions.Item>
          <Descriptions.Item label="默认最大并发 Worker">3</Descriptions.Item>
          <Descriptions.Item label="单任务 Token 预算">120,000</Descriptions.Item>
          <Descriptions.Item label="最大返修轮次">2 轮（熔断转人工）</Descriptions.Item>
        </Descriptions>
      </Card>
      <Card size="small" title="当前项目可用角色模板池">
        <Table
          size="small"
          rowKey="id"
          dataSource={agents.data ?? []}
          pagination={false}
          columns={[
            { title: '模板名称', dataIndex: 'name' },
            { title: '标识', dataIndex: 'slug', render: (v: string) => <Tag>{v}</Tag> },
            { title: '版本', dataIndex: 'version', width: 90 },
            {
              title: '权限范围',
              key: 'scope',
              render: (_: unknown, row) => (
                <Space size={4}>
                  <Tag>工具 {(row.allowed_tools ?? []).length || '默认'}</Tag>
                  <Tag>Skill {(row.allowed_skills ?? []).length}</Tag>
                </Space>
              ),
            },
            { title: '状态', dataIndex: 'enabled', width: 90, render: (v: boolean) => <Tag color={v ? 'green' : 'default'}>{v ? '已启用' : '已停用'}</Tag> },
          ]}
        />
      </Card>
    </div>
  );
}
