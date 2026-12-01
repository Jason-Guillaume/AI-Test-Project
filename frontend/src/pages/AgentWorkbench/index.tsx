/**
 * Agent 工作台（三栏交互参考 ARTEX，基于 Ant Design 5 + ProComponents 全自研）：
 * 左侧：新建会话、历史会话列表、Agent 切换；
 * 中间：对话流、工具调用卡片、待审批卡片（批准/拒绝）；
 * 右侧：当前 Agent 配置、已加载 Skill、可用 Tool、Token 用量与 Trace ID。
 */
import { PlusOutlined, RobotOutlined, SendOutlined, ToolOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Card, Col, Input, List, Row, Select, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { getErrorMessage } from '@/api/client';
import { aiWorkspaceApi, type AgentMessageItem, type AgentSessionItem, type ApprovalItem } from '@/api/aiWorkspace';
import { PageShell } from '@/components/PageShell';
import { ProjectSelector } from '@/components/ProjectSelector';
import { EmptyView } from '@/components/StatusView';

export function AgentWorkbenchPage() {
  const { message } = App.useApp();
  const [projectId, setProjectId] = useState<number | null>(null);
  const [selectedAgentId, setSelectedAgentId] = useState<number | undefined>(undefined);
  const [activeSession, setActiveSession] = useState<AgentSessionItem | null>(null);
  const [inputText, setInputText] = useState('');
  const [sending, setSending] = useState(false);

  const agentsQuery = useQuery({ queryKey: ['agents', projectId], queryFn: () => aiWorkspaceApi.listAgents(projectId!), enabled: projectId !== null });
  const sessionsQuery = useQuery({ queryKey: ['agent-sessions', projectId], queryFn: () => aiWorkspaceApi.listSessions(projectId!), enabled: projectId !== null });
  const messagesQuery = useQuery({
    queryKey: ['agent-messages', projectId, activeSession?.id],
    queryFn: () => aiWorkspaceApi.listMessages(projectId!, activeSession!.id),
    enabled: projectId !== null && activeSession !== null,
  });
  const approvalsQuery = useQuery({ queryKey: ['agent-approvals', projectId], queryFn: () => aiWorkspaceApi.listApprovals(projectId!), enabled: projectId !== null });

  const currentAgent = (agentsQuery.data || []).find((a) => a.id === (activeSession?.agent_id || selectedAgentId)) || agentsQuery.data?.[0];

  const handleNewSession = async () => {
    if (!projectId) return;
    const sess = await aiWorkspaceApi.createSession(projectId, { agent_id: currentAgent?.id, title: `对话 ${new Date().toLocaleTimeString()}` });
    setActiveSession(sess);
    void sessionsQuery.refetch();
  };

  const handleSend = async () => {
    if (!projectId || !inputText.trim()) return;
    setSending(true);
    try {
      let sess = activeSession;
      if (!sess) {
        sess = await aiWorkspaceApi.createSession(projectId, { agent_id: currentAgent?.id, title: inputText.trim().slice(0, 20) });
        setActiveSession(sess);
      }
      await aiWorkspaceApi.chatTurn(projectId, sess.id, { message: inputText.trim() });
      setInputText('');
      void messagesQuery.refetch();
      void sessionsQuery.refetch();
      void approvalsQuery.refetch();
    } catch (err) {
      message.error(getErrorMessage(err));
    } finally {
      setSending(false);
    }
  };

  return (
    <PageShell
      title="Agent 工作台"
      subTitle="基于 Pydantic AI（零 LangGraph）的受控测试 Agent、工具调用与人工审批工作台"
      extra={[<ProjectSelector key="ps" value={projectId} onChange={(id) => { setProjectId(id); setActiveSession(null); }} />]}
    >
      {!projectId ? (
        <EmptyView description="请先选择项目" />
      ) : (
        <Row gutter={16}>
          {/* 左侧：会话与 Agent 切换 */}
          <Col xs={24} md={6}>
            <Card
              title="会话列表"
              size="small"
              extra={<Button type="primary" size="small" icon={<PlusOutlined />} onClick={() => void handleNewSession()}>新建</Button>}
            >
              <Select
                style={{ width: '100%', marginBottom: 12 }}
                placeholder="切换预置 Agent"
                value={currentAgent?.id}
                onChange={setSelectedAgentId}
                options={(agentsQuery.data || []).map((a) => ({ label: a.name, value: a.id }))}
              />
              <List<AgentSessionItem>
                size="small"
                dataSource={sessionsQuery.data || []}
                renderItem={(s) => (
                  <List.Item
                    style={{
                      cursor: 'pointer',
                      background: activeSession?.id === s.id ? '#e6f4ff' : undefined,
                      padding: '8px',
                      borderRadius: 6,
                    }}
                    onClick={() => setActiveSession(s)}
                  >
                    <Space direction="vertical" size={0}>
                      <Typography.Text strong>{s.title}</Typography.Text>
                      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                        Tokens: {s.total_tokens} · {s.status}
                      </Typography.Text>
                    </Space>
                  </List.Item>
                )}
              />
            </Card>
          </Col>

          {/* 中间：对话流、工具卡片与审批卡片 */}
          <Col xs={24} md={12}>
            <Card title={activeSession ? `会话：${activeSession.title}` : '新建对话'} size="small">
              <div style={{ minHeight: 360, maxHeight: 460, overflowY: 'auto', marginBottom: 12 }}>
                {(messagesQuery.data || []).map((m: AgentMessageItem) => (
                  <Card
                    key={m.id}
                    size="small"
                    style={{ marginBottom: 8, background: m.role === 'user' ? '#f6ffed' : '#fafafa' }}
                    title={
                      <Space>
                        <RobotOutlined />
                        <span>{m.role === 'user' ? '用户' : 'Agent'}</span>
                        {m.trace_id ? <Tag color="default">trace:{m.trace_id.slice(0, 8)}</Tag> : null}
                      </Space>
                    }
                  >
                    <Typography.Paragraph style={{ whiteSpace: 'pre-wrap', marginBottom: 6 }}>
                      {m.content}
                    </Typography.Paragraph>
                    {m.tool_calls_json?.length ? (
                      <Space direction="vertical" style={{ width: '100%' }}>
                        {m.tool_calls_json.map((ev, i) => (
                          <Tag key={i} icon={<ToolOutlined />} color={ev.status === 'approval_required' ? 'orange' : 'blue'}>
                            Tool: {String(ev.tool)} ({String(ev.status)})
                          </Tag>
                        ))}
                      </Space>
                    ) : null}
                  </Card>
                ))}

                {/* 待审批卡片 */}
                {(approvalsQuery.data || [])
                  .filter((a: ApprovalItem) => a.status === 'pending')
                  .map((ap: ApprovalItem) => (
                    <Card
                      key={ap.id}
                      size="small"
                      style={{ borderColor: '#faad14', marginBottom: 8 }}
                      title={`待人工审批：${ap.tool_name}`}
                    >
                      <Typography.Paragraph style={{ marginBottom: 8 }}>{ap.operation_summary}</Typography.Paragraph>
                      <Space>
                        <Button
                          size="small"
                          type="primary"
                          onClick={async () => {
                            await aiWorkspaceApi.decideApproval(projectId, ap.id, true);
                            message.success('已批准并执行');
                            void approvalsQuery.refetch();
                          }}
                        >
                          批准执行
                        </Button>
                        <Button
                          size="small"
                          danger
                          onClick={async () => {
                            await aiWorkspaceApi.decideApproval(projectId, ap.id, false);
                            message.info('已拒绝');
                            void approvalsQuery.refetch();
                          }}
                        >
                          拒绝
                        </Button>
                      </Space>
                    </Card>
                  ))}
              </div>

              <Space.Compact style={{ width: '100%' }}>
                <Input
                  placeholder="输入测试指令（例如：查询当前项目接口 / 执行测试套件 / 创建缺陷草稿）"
                  value={inputText}
                  onChange={(e) => setInputText(e.target.value)}
                  onPressEnter={() => void handleSend()}
                />
                <Button type="primary" icon={<SendOutlined />} loading={sending} onClick={() => void handleSend()}>
                  发送
                </Button>
              </Space.Compact>
            </Card>
          </Col>

          {/* 右侧：上下文、配置、已加载 Skill 与可用 Tool */}
          <Col xs={24} md={6}>
            <Card title="运行上下文" size="small">
              <Space direction="vertical" style={{ width: '100%' }} size="small">
                <div><strong>当前 Agent：</strong>{currentAgent?.name || '-'}</div>
                <div><strong>Token 预算：</strong>{currentAgent?.token_budget ?? '-'}</div>
                <div><strong>已用 Token：</strong>{activeSession?.total_tokens ?? 0}</div>
                <div><strong>Trace ID：</strong><Typography.Text code>{activeSession?.last_trace_id?.slice(0, 12) || '-'}</Typography.Text></div>
                <div>
                  <strong>已加载 Skill：</strong>
                  <div>{(activeSession?.loaded_skills || []).map((s) => <Tag key={s} color="purple">{s}</Tag>)}</div>
                </div>
                <div>
                  <strong>允许 Tools：</strong>
                  <div style={{ marginTop: 4 }}>
                    {(currentAgent?.allowed_tools || []).map((t) => <Tag key={t} style={{ marginBottom: 4 }}>{t}</Tag>)}
                  </div>
                </div>
              </Space>
            </Card>
          </Col>
        </Row>
      )}
    </PageShell>
  );
}
