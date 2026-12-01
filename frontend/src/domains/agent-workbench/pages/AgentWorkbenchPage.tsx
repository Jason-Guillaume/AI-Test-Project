import { PlusOutlined, SendOutlined, StopOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Card, Input, Select, Space, Typography } from 'antd';
import { useRef, useState } from 'react';
import { agentWorkbenchApi } from '../api/agentWorkbenchApi';
import { AgentConversation, AgentToolEvents } from '../components/AgentConversation';
import { ApprovalCardList } from '../components/ApprovalCardList';
import { useAgentStream } from '../hooks/useAgentStream';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { PageHeader } from '@/shared/components/PageHeader';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function AgentWorkbenchPage() {
  const { projectId, currentProject } = useWorkspace();
  return projectId && currentProject ? <AgentWorkspace projectId={projectId} orgId={currentProject.organization_id} /> : <ProjectRequiredState />;
}

function AgentWorkspace({ projectId, orgId }: { projectId: number; orgId: number }) {
  const { message } = App.useApp();
  const client = useQueryClient();
  const stream = useAgentStream(projectId);
  const [activeSessionId, selectSession] = useState<number>();
  const [modelId, selectModel] = useState<number>();
  const [agentId, selectAgent] = useState<number>();
  const [selectedSkills, setSelectedSkills] = useState<string[]>([]);
  const [prompt, setPrompt] = useState('');
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);

  const agents = useQuery({
    queryKey: queryKeys.admin.agents(projectId),
    queryFn: () => agentWorkbenchApi.listAgents(projectId),
  });
  const models = useQuery({
    queryKey: ['organizations', orgId, 'chat-models'],
    queryFn: () => agentWorkbenchApi.listModels(orgId),
  });
  const skills = useQuery({
    queryKey: queryKeys.admin.skills(projectId),
    queryFn: () => agentWorkbenchApi.listSkills(projectId),
  });
  const sessions = useQuery({
    queryKey: queryKeys.agentWorkbench.sessions(projectId),
    queryFn: () => agentWorkbenchApi.listSessions(projectId),
  });
  const session = sessions.data?.find((item) => item.id === activeSessionId) ?? sessions.data?.[0];
  const sessionId = activeSessionId ?? session?.id;
  const messages = useQuery({
    queryKey: queryKeys.agentWorkbench.messages(projectId, sessionId ?? 0),
    queryFn: () => agentWorkbenchApi.listMessages(projectId, sessionId!),
    enabled: Boolean(sessionId),
  });
  const approvals = useQuery({
    queryKey: queryKeys.agentWorkbench.approvals(projectId),
    queryFn: () => agentWorkbenchApi.listApprovals(projectId),
  });
  const availableAgents = agents.data?.filter((item) => item.enabled) ?? [];

  const createSession = useMutation({
    mutationFn: () => agentWorkbenchApi.createSession(projectId, {
      agent_id: agentId ?? availableAgents[0]?.id ?? null,
      title: `测试会话 ${(sessions.data?.length ?? 0) + 1}`,
    }),
    onSuccess: (created) => {
      selectSession(created.id);
      return client.invalidateQueries({ queryKey: queryKeys.agentWorkbench.sessions(projectId) });
    },
    onError: (cause) => message.error(getErrorMessage(cause)),
  });
  const decide = useMutation({
    mutationFn: ({ id, approve }: { id: number; approve: boolean }) =>
      agentWorkbenchApi.decideApproval(projectId, id, approve),
    onSuccess: () => {
      message.success('审批决策已提交');
      void client.invalidateQueries({ queryKey: queryKeys.agentWorkbench.approvals(projectId) });
      if (sessionId) void client.invalidateQueries({ queryKey: queryKeys.agentWorkbench.messages(projectId, sessionId) });
    },
    onError: (cause) => message.error(getErrorMessage(cause)),
  });

  async function send() {
    if (sendingRef.current || !prompt.trim()) return;
    sendingRef.current = true;
    setSending(true);
    try {
      const target = sessionId ?? (await createSession.mutateAsync()).id;
      if (sessionId === target && session?.status === 'cancelled') await agentWorkbenchApi.restoreSession(projectId, target);
      if (await stream.send(target, prompt.trim(), selectedSkills, modelId)) setPrompt('');
    } catch (cause) {
      if (sessionId) message.error(getErrorMessage(cause));
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  }

  return (
    <div className="atp-page-shell">
      <PageHeader title="Agent 工作台" subtitle="对话、工具调用和人工审批" />
      <SplitWorkspace sizes={[23, 50, 27]} minimums={[17, 36, 23]} label="调整 Agent 工作台宽度">
        <Card size="small" title="会话">
          <div className="atp-page-shell">
            <Select
              aria-label="新会话 Agent" placeholder="新会话 Agent" value={agentId}
              options={availableAgents.map((item) => ({ value: item.id, label: item.name }))}
              onChange={selectAgent} loading={agents.isPending}
            />
            <Button icon={<PlusOutlined />} disabled={sending} loading={createSession.isPending}
              onClick={() => createSession.mutate()}>新建会话</Button>
            {agents.isError && <Alert type="error" message="Agent 列表加载失败" />}
            {sessions.isPending && <LoadingState />}
            {sessions.isError && <ErrorState error={sessions.error} onRetry={sessions.refetch} />}
            {sessions.data?.length === 0 && <EmptyState description="暂无会话" />}
            <div className="atp-session-list">
              {sessions.data?.map((item) => (
                <Button key={item.id} disabled={sending}
                  type={sessionId === item.id ? 'primary' : 'text'}
                  onClick={() => selectSession(item.id)}>{item.title}</Button>
              ))}
            </div>
          </div>
        </Card>
        <Card size="small" title={session?.title ?? '对话'}
          extra={session && <StatusTag value={session.status} />}>
          <div className="atp-page-shell">
            {sessionId && messages.isError ? (
              <ErrorState error={messages.error} onRetry={messages.refetch} />
            ) : sessionId && messages.isPending && !stream.running ? (
              <LoadingState />
            ) : (
              <AgentConversation messages={messages.data ?? []} running={stream.running} draft={stream.draft} />
            )}
            {stream.error && <Alert type="error" message={stream.error} showIcon />}
            {models.data?.some((item) => item.is_active) && <Select
              size="small" aria-label="对话模型" placeholder="使用 Agent 默认模型" allowClear
              value={modelId} disabled={sending} onChange={selectModel}
              options={models.data.filter((item) => item.is_active).map((item) => ({ value: item.id, label: item.name }))}
            />}
            <Select aria-label="挂载 Skill" size="small" mode="multiple" placeholder="挂载 Skill"
              value={selectedSkills} disabled={sending} onChange={setSelectedSkills} loading={skills.isPending}
              options={(skills.data ?? []).filter((item) => item.enabled).map((item) => ({ value: item.slug, label: item.name }))} />
            <Input.TextArea aria-label="测试任务" placeholder="输入测试任务" autoSize={{ minRows: 2, maxRows: 5 }}
              value={prompt} disabled={sending} onChange={(event) => setPrompt(event.target.value)} />
            {stream.running ? (
              <Button danger icon={<StopOutlined />} onClick={() => sessionId && void stream.stop(sessionId)}>停止生成</Button>
            ) : (
              <Button type="primary" icon={<SendOutlined />} loading={sending} disabled={!prompt.trim()}
                onClick={() => void send()}>{stream.error ? '重试' : '发送'}</Button>
            )}
          </div>
        </Card>
        <Space direction="vertical" className="atp-full-width">
          <Card size="small" title="任务详情">
            <Space direction="vertical">
              <Typography.Text type="secondary">用量 {session?.total_tokens ?? 0} Token</Typography.Text>
              {(stream.traceId || session?.last_trace_id) && <Typography.Text copyable>
                {stream.traceId || session?.last_trace_id}
              </Typography.Text>}
              {session?.context_summary && <Typography.Paragraph ellipsis={{ rows: 4, expandable: true }}>
                {session.context_summary}
              </Typography.Paragraph>}
            </Space>
            <AgentToolEvents events={stream.events} />
          </Card>
          <Card size="small" title="人工审批">
            {approvals.isError ? <ErrorState error={approvals.error} onRetry={approvals.refetch} /> : (
              <ApprovalCardList approvals={approvals.data ?? []} loading={decide.isPending}
                onDecide={(id, approve) => decide.mutate({ id, approve })} />
            )}
          </Card>
        </Space>
      </SplitWorkspace>
    </div>
  );
}
