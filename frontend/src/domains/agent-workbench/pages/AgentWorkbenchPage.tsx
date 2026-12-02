/**
 * SuperAgent 三栏可缩放协作工作台（/workspace/ai/workbench/:taskId）：
 * - 左栏：任务列表搜索与切换 + 新建任务入口；
 * - 中栏：始终可用的 Supervisor 非阻塞对话流 + 内嵌计划摘要/缺失信息/审批卡；
 * - 右栏：任务级控制栏（暂停/恢复/取消/重启恢复）+ 5 个协同视图 Tab，实时接入 useTaskEventStream。
 */
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Button, Card, Input, Space, Tag, Typography } from 'antd';
import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { agentWorkbenchApi } from '../api/agentWorkbenchApi';
import { superagentApi, type TaskDetailResponse } from '../api/superagentApi';
import { SupervisorChatPane } from '../components/SupervisorChatPane';
import { WorkbenchRightPane } from '../components/WorkbenchRightPane';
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
  const { context, setActiveTaskId } = usePageContext();

  const [taskSearch, setTaskSearch] = useState('');
  const [activeTab, setActiveTab] = useState(() => searchParams.get('tab') || 'workers');
  const [selectedArtifactId, setSelectedArtifactId] = useState<number | null>(() => {
    const raw = searchParams.get('artifactId');
    return raw && /^\d+$/.test(raw) ? Number(raw) : null;
  });
  const [streamNonce, setStreamNonce] = useState(0);

  const tasksQuery = useQuery({
    queryKey: ['superagent', projectId, 'tasks'],
    queryFn: () => superagentApi.listTasks(projectId, { limit: 100 }),
  });

  const parsedRouteId = routeTaskId && /^\d+$/.test(routeTaskId) ? Number(routeTaskId) : undefined;
  const activeTaskId = parsedRouteId ?? tasksQuery.data?.[0]?.id;

  useEffect(() => {
    setActiveTaskId(activeTaskId ?? null);
  }, [activeTaskId, setActiveTaskId]);

  useEffect(() => {
    const tabParam = searchParams.get('tab');
    const artParam = searchParams.get('artifactId');
    if (tabParam) setActiveTab(tabParam);
    if (artParam && /^\d+$/.test(artParam)) setSelectedArtifactId(Number(artParam));
  }, [searchParams]);

  const detailQuery = useQuery({
    queryKey: ['superagent', projectId, 'task-detail', activeTaskId],
    queryFn: () => superagentApi.getTaskDetail(projectId, activeTaskId!),
    enabled: Boolean(activeTaskId),
  });

  const sessionId = detailQuery.data?.task.session_id;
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
    projectId,
    taskId: activeTaskId,
    onSnapshot: handleSnapshot,
    reconnectTrigger: streamNonce,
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
    planVersion: detailQuery.data?.task.current_plan_version,
    pageContext: context,
    onRefresh: refreshAll,
    onBumpStream: () => setStreamNonce((n) => n + 1),
  });

  const filteredTasks = (tasksQuery.data ?? []).filter((t) => {
    const q = taskSearch.trim().toLowerCase();
    return !q || `${t.title} ${t.goal} #${t.id}`.toLowerCase().includes(q);
  });

  const detail = detailQuery.data;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="SuperAgent 协作工作台"
        subtitle={`当前项目：${projectName} · 持久化 SSE 游标续传、版本化 DAG 计划、Worker 并发监控与产物审核入库`}
        extra={(
          <Space>
            <Button icon={<ReloadOutlined />} onClick={() => void refreshAll()}>刷新</Button>
            <Button onClick={() => navigate('/workspace/ai/inbox')}>待处理事项</Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => navigate('/workspace/ai/new')}>新建任务</Button>
          </Space>
        )}
      />

      <SplitWorkspace
        storageKey="superagent-workbench-3pane"
        sizes={[20, 38, 42]}
        minimums={[16, 28, 30]}
        label="调整 SuperAgent 三栏工作台宽度"
      >
        <Card size="small" title={`协作任务 (${filteredTasks.length})`}>
          <Space direction="vertical" size={8} className="atp-full-width">
            <Input.Search size="small" allowClear placeholder="搜索任务标题或 ID" value={taskSearch} onChange={(e) => setTaskSearch(e.target.value)} />
            {tasksQuery.isPending ? <LoadingState /> : tasksQuery.isError ? <ErrorState error={tasksQuery.error} onRetry={tasksQuery.refetch} /> : filteredTasks.length === 0 ? (
              <EmptyState description="暂无协作任务，点击右上角发起新任务" />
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
                      <Typography.Text strong style={{ color: 'inherit', fontSize: 12.5 }} ellipsis>#{item.id} {item.title}</Typography.Text>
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
        </Card>

        {!activeTaskId ? (
          <Card size="small"><EmptyState description="请从左侧选择任务或发起新任务" /></Card>
        ) : detailQuery.isPending && !detail ? (
          <Card size="small"><LoadingState tip="正在加载协作任务详情…" /></Card>
        ) : detailQuery.isError || !detail ? (
          <Card size="small"><ErrorState error={detailQuery.error} onRetry={detailQuery.refetch} /></Card>
        ) : (
          <SupervisorChatPane
            task={detail.task} latestPlan={detail.plans[0]} humanRequests={detail.human_requests}
            messages={messagesQuery.data ?? []} messagesLoading={messagesQuery.isPending} messagesError={messagesQuery.error}
            onRetryMessages={() => void messagesQuery.refetch()}
            streamState={stream.connectionState} streamCursor={stream.cursor} streamError={stream.error}
            onReconnectStream={stream.reconnect} sendingChat={actions.sendingChat}
            confirmingPlan={actions.confirmingPlan} respondingReqId={actions.respondingReqId}
            onSendChat={actions.sendChat} chatDraft={actions.chatDraft} onCancelChat={actions.cancelChat} onConfirmPlan={(v) => void actions.confirmPlan(v)}
            onRespondHuman={actions.respondHuman}
            onJumpTab={(tabKey, artifactId) => {
              setActiveTab(tabKey);
              if (artifactId) setSelectedArtifactId(artifactId);
              const next = new URLSearchParams(searchParams);
              next.set('tab', tabKey);
              if (artifactId) next.set('artifactId', String(artifactId));
              setSearchParams(next, { replace: true });
            }}
          />
        )}

        {detail ? (
          <WorkbenchRightPane
            projectId={projectId} detail={detail} liveEvents={stream.events} activeTab={activeTab}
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
        ) : (
          <Card size="small"><EmptyState description="选中任务后展示执行监控、计划图、产物审核与 Trace" /></Card>
        )}
      </SplitWorkspace>
    </div>
  );
}
