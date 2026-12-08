/**
 * SuperAgent 三栏可缩放/可折叠协作工作台（/workspace/ai/workbench/:taskId）：
 * - 左栏：支持在「执行任务」与「历史对话」间切换，清晰区分对话与执行记录；
 * - 中栏：对话为主表面（Supervisor 流式回答、紧凑计划摘要、内嵌人工补充与审批、IME 安全输入）；
 * - 右栏：当存在计划、Worker 或草稿产物时自动展开，支持随时折叠/展开，详细 Trace 与用量收纳至「诊断」页签。
 */
import { MenuFoldOutlined, MenuUnfoldOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Button, Card, Input, Segmented, Space, Tag, Typography } from 'antd';
import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { agentWorkbenchApi } from '../api/agentWorkbenchApi';
import { parseDeepLinkContextParams } from '../api/contextScopeHelpers';
import { superagentApi, type TaskDetailResponse } from '../api/superagentApi';
import { ConversationSidebar } from '../components/ConversationSidebar';
import { SupervisorChatPane } from '../components/SupervisorChatPane';
import { WorkbenchRightPane } from '../components/WorkbenchRightPane';
import { useConversationSession } from '../hooks/useConversationSession';
import { useTaskEventStream } from '../hooks/useTaskEventStream';
import { useWorkbenchActions } from '../hooks/useWorkbenchActions';
import { queryKeys } from '@/shared/api/queryKeys';
import { PageHeader } from '@/shared/components/PageHeader';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { usePageContext } from '@/shared/context/PageContext';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function AgentWorkbenchPage() {
  const { projectId, currentProject } = useWorkspace();
  if (!projectId || !currentProject) return <ProjectRequiredState />;
  return <AgentWorkbenchBody projectId={projectId} projectName={currentProject.name} />;
}

function AgentWorkbenchBody({ projectId, projectName }: { projectId: number; projectName: string }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { taskId: routeTaskId } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const { context, addExtraRef, setActiveTaskId } = usePageContext();

  const [leftView, setLeftView] = useState<'tasks' | 'conversations'>('tasks');
  const [taskSearch, setTaskSearch] = useState('');
  const [activeTab, setActiveTab] = useState(() => searchParams.get('tab') || 'workers');
  const [rightCollapsed, setRightCollapsed] = useState(false);
  const [selectedArtifactId, setSelectedArtifactId] = useState<number | null>(() => {
    const raw = searchParams.get('artifactId');
    return raw && /^\d+$/.test(raw) ? Number(raw) : null;
  });
  const [streamNonce, setStreamNonce] = useState(0);

  const tasksQuery = useQuery({
    queryKey: ['superagent', projectId, 'tasks'],
    queryFn: () => superagentApi.listTasks(projectId, { limit: 100 }),
  });

  const conv = useConversationSession({ projectId, scopeKey: 'workbench' });

  const parsedRouteId = routeTaskId && /^\d+$/.test(routeTaskId) ? Number(routeTaskId) : undefined;
  const activeTaskId = parsedRouteId ?? tasksQuery.data?.[0]?.id;

  useEffect(() => {
    setActiveTaskId(activeTaskId ?? null);
  }, [activeTaskId, setActiveTaskId]);

  useEffect(() => {
    const tabParam = searchParams.get('tab');
    const artParam = searchParams.get('artifactId');
    if (tabParam) {
      setActiveTab(tabParam);
      setRightCollapsed(false);
    }
    if (artParam && /^\d+$/.test(artParam)) setSelectedArtifactId(Number(artParam));

    const deepRefs = parseDeepLinkContextParams(searchParams, projectId);
    if (deepRefs.length > 0) {
      for (const item of deepRefs) addExtraRef(item);
      const next = new URLSearchParams(searchParams);
      next.delete('context_type');
      next.delete('context_ids');
      next.delete('recursive');
      setSearchParams(next, { replace: true });
    }
  }, [addExtraRef, projectId, searchParams, setSearchParams]);

  const detailQuery = useQuery({
    queryKey: ['superagent', projectId, 'task-detail', activeTaskId],
    queryFn: () => superagentApi.getTaskDetail(projectId, activeTaskId!),
    enabled: Boolean(activeTaskId),
  });

  const detail = detailQuery.data;
  const hasWorkspaceArtifacts = Boolean(
    detail && (detail.plans.length > 0 || detail.workers.length > 0 || detail.artifacts.length > 0),
  );
  const showRightPane = Boolean(detail && hasWorkspaceArtifacts && !rightCollapsed);

  const sessionId = detail?.task.session_id;
  const messagesQuery = useQuery({
    queryKey: queryKeys.agentWorkbench.messages(projectId, sessionId ?? 0),
    queryFn: () => agentWorkbenchApi.listMessages(projectId, sessionId!),
    enabled: Boolean(sessionId),
  });

  const handleSnapshot = useCallback((snapshot: TaskDetailResponse) => {
    queryClient.setQueryData(['superagent', projectId, 'task-detail', snapshot.task.id], snapshot);
    void queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'tasks'] });
    void queryClient.invalidateQueries({ queryKey: queryKeys.agentWorkbench.messages(projectId, snapshot.task.session_id) });
    void queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'ai-traces', snapshot.task.id] });
  }, [projectId, queryClient]);

  const stream = useTaskEventStream({
    projectId, taskId: activeTaskId, onSnapshot: handleSnapshot, reconnectTrigger: streamNonce,
  });

  const refreshAll = useCallback(async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'tasks'] }),
      activeTaskId ? queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'task-detail', activeTaskId] }) : Promise.resolve(),
      sessionId ? queryClient.invalidateQueries({ queryKey: queryKeys.agentWorkbench.messages(projectId, sessionId) }) : Promise.resolve(),
      activeTaskId ? queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'ai-traces', activeTaskId] }) : Promise.resolve(),
    ]);
  }, [activeTaskId, projectId, queryClient, sessionId]);

  const actions = useWorkbenchActions({
    projectId,
    activeTaskId,
    planVersion: detail?.task.current_plan_version,
    pageContext: context,
    onRefresh: refreshAll,
    onBumpStream: () => setStreamNonce((n) => n + 1),
  });

  const filteredTasks = (tasksQuery.data ?? []).filter((t) => {
    const q = taskSearch.trim().toLowerCase();
    return !q || `${t.title} ${t.goal} #${t.id}`.toLowerCase().includes(q);
  });

  const leftPane = (
    <Card
      size="small"
      title={(
        <Segmented
          size="small"
          value={leftView}
          onChange={(v) => setLeftView(v as 'tasks' | 'conversations')}
          options={[
            { label: `任务 (${filteredTasks.length})`, value: 'tasks' },
            { label: `对话 (${conv.conversationsTotal})`, value: 'conversations' },
          ]}
        />
      )}
    >
      {leftView === 'conversations' ? (
        <ConversationSidebar
          conversations={conv.conversations}
          total={conv.conversationsTotal}
          hasMore={conv.hasMoreConversations}
          loadingMore={conv.loadingMoreConversations}
          onLoadMore={conv.loadMoreConversations}
          loading={conv.conversationsLoading}
          error={conv.conversationsError}
          activeSessionId={sessionId ?? conv.activeSessionId}
          searchText={conv.searchText}
          includeArchived={conv.includeArchived}
          onSearchChange={conv.setSearchText}
          onToggleIncludeArchived={conv.setIncludeArchived}
          onSelect={(sid) => {
            const matched = conv.conversations.find((c) => c.id === sid);
            if (matched?.active_task_id) navigate(`/workspace/ai/workbench/${matched.active_task_id}`);
            else {
              conv.setActiveSessionId(sid);
              navigate('/workspace/ai/new');
            }
          }}
          onCreateNew={() => navigate('/workspace/ai/new')}
          onRename={conv.renameConversation}
          onToggleArchive={conv.toggleArchiveConversation}
          onRetry={() => void conv.refetchConversations()}
        />
      ) : (
        <Space direction="vertical" size={8} className="atp-full-width">
          <Input.Search size="small" allowClear placeholder="搜索任务标题或 ID" value={taskSearch} onChange={(e) => setTaskSearch(e.target.value)} />
          {tasksQuery.isPending ? <LoadingState /> : tasksQuery.isError ? <ErrorState error={tasksQuery.error} onRetry={tasksQuery.refetch} /> : filteredTasks.length === 0 ? (
            <EmptyState description="暂无协作任务，前往「AI 对话」即可直接提问或发起任务" />
          ) : (
            <div className="atp-session-list">
              {filteredTasks.map((item) => (
                <Button
                  key={item.id}
                  type={item.id === activeTaskId ? 'primary' : 'text'}
                  style={{ height: 'auto', paddingBlock: 6, whiteSpace: 'normal' }}
                  onClick={() => navigate(`/workspace/ai/workbench/${item.id}`)}
                >
                  <Space direction="vertical" size={2} className="atp-full-width">
                    <Typography.Text strong style={{ color: 'inherit', fontSize: 13 }} ellipsis>#{item.id} {item.title}</Typography.Text>
                    <Space size={4} wrap>
                      <StatusTag value={item.phase} />
                      <Tag style={{ margin: 0 }}>v{item.current_plan_version}</Tag>
                    </Space>
                  </Space>
                </Button>
              ))}
            </div>
          )}
        </Space>
      )}
    </Card>
  );

  const centerPane = !activeTaskId ? (
    <Card size="small"><EmptyState description="请从左侧选择任务，或前往「AI 对话」开始新会话" /></Card>
  ) : detailQuery.isPending && !detail ? (
    <Card size="small"><LoadingState tip="正在加载协作任务详情…" /></Card>
  ) : detailQuery.isError || !detail ? (
    <Card size="small"><ErrorState error={detailQuery.error} onRetry={detailQuery.refetch} /></Card>
  ) : (
    <SupervisorChatPane
      task={detail.task} latestPlan={detail.plans[0]} humanRequests={detail.human_requests}
      liveEvents={stream.events}
      messages={messagesQuery.data ?? []} messagesLoading={messagesQuery.isPending} messagesError={messagesQuery.error}
      onRetryMessages={() => void messagesQuery.refetch()}
      streamState={stream.connectionState} streamCursor={stream.cursor} streamError={stream.error}
      onReconnectStream={stream.reconnect} sendingChat={actions.sendingChat}
      confirmingPlan={actions.confirmingPlan} respondingReqId={actions.respondingReqId}
      onSendChat={actions.sendChat} chatDraft={actions.chatDraft} onCancelChat={actions.cancelChat} onConfirmPlan={(v) => void actions.confirmPlan(v)}
      onRespondHuman={actions.respondHuman}
      onJumpTab={(tabKey, artifactId) => {
        setActiveTab(tabKey);
        setRightCollapsed(false);
        if (artifactId) setSelectedArtifactId(artifactId);
        const next = new URLSearchParams(searchParams);
        next.set('tab', tabKey);
        if (artifactId) next.set('artifactId', String(artifactId));
        setSearchParams(next, { replace: true });
      }}
    />
  );

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="SuperAgent 协作工作台"
        subtitle={`当前项目：${projectName} · 对话为主界面，任务执行、计划修订与草稿审核按需展开`}
        extra={(
          <Space wrap>
            <Button icon={<ReloadOutlined />} onClick={() => void refreshAll()}>刷新</Button>
            {hasWorkspaceArtifacts ? (
              <Button
                icon={rightCollapsed ? <MenuFoldOutlined /> : <MenuUnfoldOutlined />}
                onClick={() => setRightCollapsed((prev) => !prev)}
              >
                {rightCollapsed ? '展开任务工作区' : '收起任务工作区'}
              </Button>
            ) : null}
            <Button onClick={() => navigate('/workspace/ai/inbox')}>待处理事项</Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => navigate('/workspace/ai/new')}>新建对话</Button>
          </Space>
        )}
      />

      {showRightPane && detail ? (
        <SplitWorkspace
          storageKey="superagent-workbench-3pane"
          sizes={[20, 38, 42]}
          minimums={[16, 28, 30]}
          label="调整 SuperAgent 三栏工作台宽度"
        >
          {leftPane}
          {centerPane}
          <WorkbenchRightPane
            projectId={projectId} detail={detail} liveEvents={stream.events}
            hasOlderEvents={stream.hasOlderEvents} loadingOlder={stream.loadingOlder} onLoadOlderEvents={stream.loadOlderEvents}
            activeTab={activeTab}
            selectedArtifactId={selectedArtifactId} taskActionBusy={actions.taskActionBusy}
            busyWorkerId={actions.busyWorkerId} confirmingPlan={actions.confirmingPlan}
            revisingPlan={actions.revisingPlan} onTabChange={setActiveTab}
            onSelectArtifact={setSelectedArtifactId}
            onTaskControl={(act) => void actions.controlTask(act)}
            onControlWorker={(wid, act) => void actions.controlWorker(wid, act)}
            onConfirmPlan={(ver) => void actions.confirmPlan(ver)}
            onRevisePlan={actions.revisePlan}
            onRefreshAll={() => void refreshAll()}
          />
        </SplitWorkspace>
      ) : (
        <SplitWorkspace
          storageKey="superagent-workbench-2pane"
          sizes={[24, 76]}
          minimums={[18, 45]}
          label="调整 SuperAgent 两栏对话宽度"
        >
          {leftPane}
          {centerPane}
        </SplitWorkspace>
      )}
    </div>
  );
}
