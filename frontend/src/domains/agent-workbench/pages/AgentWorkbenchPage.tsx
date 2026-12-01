/**
 * Agent 工作台页面（基于 Pydantic AI 后端）：
 * 支持多会话管理、真实 SSE 流式对话、工具调用时间线、高风险审批卡片、技能挂载与运行日志追踪。
 */
import { PlusOutlined, SendOutlined, StopOutlined, ToolOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, List, Select, Space, Tag, Timeline, Typography } from 'antd';
import { useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { agentWorkbenchApi } from '@/domains/agent-workbench/api/agentWorkbenchApi';
import { ApprovalCardList } from '@/domains/agent-workbench/components/ApprovalCardList';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { MarkdownViewer } from '@/shared/components/MarkdownViewer';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, safeJsonStringify } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function AgentWorkbenchPage() {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [activeSessionId, setActiveSessionId] = useState<number | null>(null);
  const [selectedSkills, setSelectedSkills] = useState<string[]>([]);
  const [prompt, setPrompt] = useState('');
  const [streaming, setStreaming] = useState(false);
  const [streamDraft, setStreamDraft] = useState('');
  const [streamEvents, setStreamEvents] = useState<string[]>([]);
  const abortRef = useRef<AbortController | null>(null);

  const agentsQuery = useQuery({
    queryKey: queryKeys.admin.agents(projectId ?? 0),
    queryFn: () => agentWorkbenchApi.listAgents(projectId!),
    enabled: Boolean(projectId),
  });
  const skillsQuery = useQuery({
    queryKey: queryKeys.admin.skills(projectId ?? 0),
    queryFn: () => agentWorkbenchApi.listSkills(projectId!),
    enabled: Boolean(projectId),
  });
  const sessionsQuery = useQuery({
    queryKey: queryKeys.agentWorkbench.sessions(projectId ?? 0),
    queryFn: () => agentWorkbenchApi.listSessions(projectId!),
    enabled: Boolean(projectId),
  });
  const currentSessionId = activeSessionId ?? sessionsQuery.data?.[0]?.id ?? null;

  const messagesQuery = useQuery({
    queryKey: queryKeys.agentWorkbench.messages(projectId ?? 0, currentSessionId ?? 0),
    queryFn: () => agentWorkbenchApi.listMessages(projectId!, currentSessionId!),
    enabled: Boolean(projectId && currentSessionId),
  });
  const approvalsQuery = useQuery({
    queryKey: queryKeys.agentWorkbench.approvals(projectId ?? 0),
    queryFn: () => agentWorkbenchApi.listApprovals(projectId!),
    enabled: Boolean(projectId),
  });

  const createSessionMutation = useMutation({
    mutationFn: () =>
      agentWorkbenchApi.createSession(projectId!, {
        agent_id: agentsQuery.data?.[0]?.id ?? null,
        title: `智能测试会话 #${(sessionsQuery.data?.length ?? 0) + 1}`,
      }),
    onSuccess: (created) => {
      setActiveSessionId(created.id);
      void queryClient.invalidateQueries({ queryKey: queryKeys.agentWorkbench.sessions(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const decideApprovalMutation = useMutation({
    mutationFn: ({ id, approve }: { id: number; approve: boolean }) =>
      agentWorkbenchApi.decideApproval(projectId!, id, approve),
    onSuccess: () => {
      message.success('审批决策已提交');
      void queryClient.invalidateQueries({ queryKey: queryKeys.agentWorkbench.approvals(projectId!) });
      if (currentSessionId) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.agentWorkbench.messages(projectId!, currentSessionId) });
      }
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const handleSend = async () => {
    if (!projectId || !prompt.trim()) return;
    let sid = currentSessionId;
    if (!sid) {
      const created = await createSessionMutation.mutateAsync();
      sid = created.id;
    }
    const text = prompt.trim();
    setPrompt('');
    setStreaming(true);
    setStreamDraft('');
    setStreamEvents([`[SSE] 开始会话 #${sid} 流式推理...`]);
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      await agentWorkbenchApi.streamTurn(
        projectId,
        sid,
        { message: text, load_skill_slugs: selectedSkills },
        (packet) => {
          setStreamEvents((prev) => [...prev.slice(-15), `[${packet.event}] ${packet.data.slice(0, 140)}`]);
          try {
            const parsed = JSON.parse(packet.data) as { delta?: string; content?: string; text?: string };
            const piece = parsed.delta ?? parsed.content ?? parsed.text ?? '';
            if (piece) setStreamDraft((prev) => prev + piece);
          } catch {
            if (packet.data !== '[DONE]') setStreamDraft((prev) => prev + packet.data);
          }
        },
        controller.signal,
      );
    } catch (e) {
      if (!(e instanceof DOMException && e.name === 'AbortError')) {
        message.error(getErrorMessage(e, 'SSE 对话中断'));
      }
    } finally {
      setStreaming(false);
      abortRef.current = null;
      void queryClient.invalidateQueries({ queryKey: queryKeys.agentWorkbench.messages(projectId, sid) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.agentWorkbench.approvals(projectId) });
    }
  };

  if (!projectId) return <ProjectRequiredState onGoProjects={() => navigate('/workspace/projects')} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="Agent 工作台"
        subtitle="基于 Pydantic AI Runtime 的实时 SSE 对话、工具调用时间线、高风险人工审批与技能按需挂载"
        extra={
          <Button type="primary" icon={<PlusOutlined />} loading={createSessionMutation.isPending} onClick={() => createSessionMutation.mutate()}>
            新建会话
          </Button>
        }
      />

      <div className="atp-split-pane" style={{ gridTemplateColumns: '230px 1fr 300px' }}>
        <Card size="small" title={`会话列表 (${sessionsQuery.data?.length ?? 0})`}>
          {(sessionsQuery.data ?? []).length === 0 ? (
            <EmptyState description="点击「新建会话」开始对话" />
          ) : (
            <List
              size="small"
              dataSource={sessionsQuery.data ?? []}
              renderItem={(s) => (
                <List.Item
                  onClick={() => setActiveSessionId(s.id)}
                  style={{
                    cursor: 'pointer',
                    padding: '8px 10px',
                    borderRadius: 6,
                    background: currentSessionId === s.id ? '#eff6ff' : 'transparent',
                  }}
                >
                  <Space direction="vertical" size={2} style={{ width: '100%' }}>
                    <Typography.Text strong ellipsis>{s.title}</Typography.Text>
                    <Space size={6}>
                      <StatusTag value={s.status} />
                      <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                        {s.total_tokens} tok
                      </Typography.Text>
                    </Space>
                  </Space>
                </List.Item>
              )}
            />
          )}
        </Card>

        <Card
          size="small"
          title="实时 SSE 对话与工具时间线"
          extra={
            <Select
              size="small"
              mode="multiple"
              placeholder="挂载 Skill"
              style={{ minWidth: 180 }}
              value={selectedSkills}
              onChange={setSelectedSkills}
              options={(skillsQuery.data ?? []).map((sk) => ({ value: sk.slug, label: sk.name }))}
            />
          }
        >
          <div style={{ minHeight: 400, maxHeight: 460, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 10, paddingRight: 4 }}>
            {(messagesQuery.data ?? []).map((msg) => (
              <div
                key={msg.id}
                style={{
                  padding: '10px 12px',
                  borderRadius: 8,
                  background: msg.role === 'user' ? '#eff6ff' : '#f8fafc',
                  border: '1px solid #e2e8f0',
                }}
              >
                <Space style={{ justifyContent: 'space-between', width: '100%', marginBottom: 6 }}>
                  <Tag color={msg.role === 'user' ? 'blue' : 'geekblue'}>
                    {msg.role === 'user' ? '我' : 'Agent'}
                  </Tag>
                  <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                    {formatDateTime(msg.created_at)}
                  </Typography.Text>
                </Space>
                <MarkdownViewer content={msg.content} />
                {msg.tool_calls_json && msg.tool_calls_json.length > 0 ? (
                  <div style={{ marginTop: 10, paddingTop: 8, borderTop: '1px dashed #cbd5e1' }}>
                    <Timeline
                      items={msg.tool_calls_json.map((rawTc, idx) => {
                        const tc = (rawTc && typeof rawTc === 'object' ? rawTc : {}) as Record<string, unknown>;
                        return {
                          dot: <ToolOutlined style={{ fontSize: 12 }} />,
                          children: (
                            <div style={{ fontSize: 12 }}>
                              <strong>{String(tc.tool_name ?? tc.name ?? `工具调用 #${idx + 1}`)}</strong>
                              <pre style={{ margin: '4px 0 0', fontSize: 11, background: '#fff', padding: 6, borderRadius: 4 }}>
                                {safeJsonStringify(rawTc)}
                              </pre>
                            </div>
                          ),
                        };
                      })}
                    />
                  </div>
                ) : null}
              </div>
            ))}
            {streaming ? (
              <div style={{ padding: '10px 12px', borderRadius: 8, background: '#f8fafc', border: '1px solid #93c5fd' }}>
                <Tag color="processing">Agent 正在流式输出...</Tag>
                <MarkdownViewer content={streamDraft || '思考与工具规划中...'} />
              </div>
            ) : null}
          </div>

          <Space.Compact style={{ width: '100%', marginTop: 12 }}>
            <Input
              placeholder="输入测试任务指令（例如：根据项目接口生成边界值测试草稿）..."
              value={prompt}
              disabled={streaming}
              onChange={(e) => setPrompt(e.target.value)}
              onPressEnter={() => void handleSend()}
            />
            {streaming ? (
              <Button danger icon={<StopOutlined />} onClick={() => abortRef.current?.abort()}>
                停止
              </Button>
            ) : (
              <Button type="primary" icon={<SendOutlined />} disabled={!prompt.trim()} onClick={() => void handleSend()}>
                发送
              </Button>
            )}
          </Space.Compact>
        </Card>

        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          <Card size="small" title={`高风险审批 (${(approvalsQuery.data ?? []).filter((a) => a.status === 'pending').length})`}>
            <ApprovalCardList
              approvals={approvalsQuery.data ?? []}
              loading={decideApprovalMutation.isPending}
              onDecide={(id, approve) => decideApprovalMutation.mutate({ id, approve })}
            />
          </Card>
          <Card size="small" title="SSE 事件轨迹">
            <div style={{ fontSize: 11.5, color: '#475569', maxHeight: 160, overflowY: 'auto' }}>
              {streamEvents.length === 0 ? '发起对话后在此展示实时事件日志' : streamEvents.map((e, i) => <div key={i}>{e}</div>)}
            </div>
          </Card>
        </Space>
      </div>
    </div>
  );
}
