/**
 * SuperAgent 三栏可缩放/可折叠协作工作台（/workspace/ai/workbench/:taskId）：
 * - 左栏：支持在「执行任务」与「历史对话」间切换，清晰区分对话与执行记录；
 * - 中栏：对话为主表面（Supervisor 流式回答、紧凑计划摘要、内嵌人工补充与审批、IME 安全输入）；
 * - 右栏：当存在计划、Worker 或草稿产物时自动展开，支持随时折叠/展开，详细 Trace 与用量收纳至「诊断」页签。
 */
import { MenuFoldOutlined, MenuUnfoldOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Button, Card, Segmented, Space } from 'antd';
import { memo, useCallback, useEffect, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { agentWorkbenchApi } from '../api/agentWorkbenchApi';
import { parseDeepLinkContextParams } from '../api/contextScopeHelpers';
import { superagentApi, type TaskDetailResponse } from '../api/superagentApi';
import { ConversationSidebar } from '../components/ConversationSidebar';
import { SupervisorChatPane } from '../components/SupervisorChatPane';
import { WorkbenchRightPane } from '../components/WorkbenchRightPane';
import { WorkbenchTaskList } from '../components/WorkbenchTaskList';
import { useConversationSession } from '../hooks/useConversationSession';
import { useTaskEventStream } from '../hooks/useTaskEventStream';
import { useWorkbenchActions } from '../hooks/useWorkbenchActions';
import { queryKeys } from '@/shared/api/queryKeys';
import { PageHeader } from '@/shared/components/PageHeader';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { usePageContext } from '@/shared/context/PageContext';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function AgentWorkbenchPage() {
  const { projectId, currentProject } = useWorkspace();
  if (!projectId || !currentProject) return <ProjectRequiredState />;
  return <AgentWorkbenchBody projectId={projectId} projectName={currentProject.name} />;
}

const WorkbenchConversationTab = memo(function WorkbenchConversationTab({
  projectId,
  sessionId,
  onTotalChange,
}: {
  projectId: number;
  sessionId?: number;
  onTotalChange: (total: number) => void;
}) {
  const navigate = useNavigate();
  const conv = useConversationSession({ projectId, scopeKey: 'workbench' });
  useEffect(() => {
    onTotalChange(conv.conversationsTotal);
  }, [conv.conversationsTotal, onTotalChange]);
  return (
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
  );
});

function AgentWorkbenchBody({ projectId, projectName }: { projectId: number; projectName: string }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { taskId: routeTaskId } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const { context, addExtraRef, setActiveTaskId } = usePageContext();

  const [leftView, setLeftView] = useState<'tasks' | 'conversations'>('tasks');
  const [activeTab, setActiveTab] = useState(() => searchParams.get('tab') || 'workers');
  const [rightCollapsed, setRightCollapsed] = useState(false);
  const [selectedArtifactId, setSelectedArtifactId] = useState<number | null>(() => {
    const raw = searchParams.get('artifactId');
    return raw && /^\d+$/.test(raw) ? Number(raw) : null;
  });
  const [streamNonce, setStreamNonce] = useState(0);

  const [tasksTotal, setTasksTotal] = useState<number | null>(null);
  const [conversationsTotal, setConversationsTotal] = useState<number | null>(null);

  const parsedRouteId = routeTaskId && /^\d+$/.test(routeTaskId) ? Number(routeTaskId) : undefined;
  // 未指定路由任务时，仅向服务端取最新一条任务作为默认选中项（不受左栏关键词影响）
  const latestTaskQuery = useQuery({
    queryKey: ['superagent', projectId, 'tasks', 'latest'],
    queryFn: () => superagentApi.listTasksPaged(projectId, { page: 1, page_size: 1, sort_by: 'id', sort_order: 'desc' }),
    enabled: parsedRouteId === undefined,
  });
  const activeTaskId = parsedRouteId ?? latestTaskQuery.data?.items[0]?.id;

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


  const leftPane = (
    <Card
      size="small"
      title={(
        <Segmented
          size="small"
          value={leftView}
          onChange={(v) => setLeftView(v as 'tasks' | 'conversations')}
          options={[
            { label: `任务 (${tasksTotal ?? '…'})`, value: 'tasks' },
            { label: `对话${conversationsTotal != null ? ` (${conversationsTotal})` : ''}`, value: 'conversations' },
          ]}
        />
      )}
    >
      {leftView === 'conversations' ? (
        <WorkbenchConversationTab projectId={projectId} sessionId={sessionId} onTotalChange={setConversationsTotal} />
      ) : (
        <WorkbenchTaskList
          projectId={projectId}
          activeTaskId={activeTaskId}
          onSelect={(id) => navigate(`/workspace/ai/workbench/${id}`)}
          onTotalChange={setTasksTotal}
        />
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
