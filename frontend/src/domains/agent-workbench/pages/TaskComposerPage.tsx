/**
 * SuperAgent 对话优先首页（/workspace/ai/new）：
 * - 以自然对话取代旧版表单前置布局：左栏历史对话，中栏极简欢迎屏 / 持久对话流，右栏按需展开任务协作区；
 * - 普通问答停留在对话内且不产生执行任务污染；点击任务模板若已有未发送草稿先确认，绝不静默覆盖。
 */
import { MenuFoldOutlined, MenuUnfoldOutlined } from '@ant-design/icons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Space, Tag, Typography } from 'antd';
import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { buildScopedPageContext, parseDeepLinkContextParams } from '../api/contextScopeHelpers';
import { superagentApi, type TaskDetailResponse } from '../api/superagentApi';
import { ConversationComposer } from '../components/ConversationComposer';
import { ConversationMessageStream } from '../components/ConversationMessageStream';
import { type ComposerAdvancedSettings } from '../components/ConversationSettingsPopover';
import { ConversationSidebar } from '../components/ConversationSidebar';
import { ConversationWelcomeHero } from '../components/ConversationWelcomeHero';
import { WorkbenchRightPane } from '../components/WorkbenchRightPane';
import { useConversationSession } from '../hooks/useConversationSession';
import { useTaskEventStream } from '../hooks/useTaskEventStream';
import { useWorkbenchActions } from '../hooks/useWorkbenchActions';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { usePageContext } from '@/shared/context/PageContext';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

const DEFAULT_SETTINGS: ComposerAdvancedSettings = {
  mode: 'auto', roleModelIds: {}, maxConcurrency: 3,
};

export function TaskComposerPage() {
  const { projectId, currentProject } = useWorkspace();
  if (!projectId || !currentProject) return <ProjectRequiredState />;
  return <ConversationHomeBody projectId={projectId} projectName={currentProject.name} organizationId={currentProject.organization_id} />;
}

function ConversationHomeBody({ projectId, projectName, organizationId }: { projectId: number; projectName: string; organizationId: number }) {
  const { modal } = App.useApp();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const queryClient = useQueryClient();
  const { context, addExtraRef, removeExtraRef, setActiveTaskId } = usePageContext();

  useEffect(() => {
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

  const [settings, setSettings] = useState<ComposerAdvancedSettings>(DEFAULT_SETTINGS);
  const [rightOpen, setRightOpen] = useState(false);
  const [activeTab, setActiveTab] = useState('workers');
  const [selectedArtifactId, setSelectedArtifactId] = useState<number | null>(null);
  const [streamNonce, setStreamNonce] = useState(0);

  const conv = useConversationSession({
    projectId,
    scopeKey: 'home',
    onTaskCreated: (taskId) => {
      setActiveTaskId(taskId);
      setRightOpen(true);
    },
  });
  const inputText = conv.draft;
  const setInputText = conv.setDraft;

  const activeTaskId = conv.detail?.conversation.active_task_id ?? undefined;
  const detailQuery = useQuery({
    queryKey: ['superagent', projectId, 'task-detail', activeTaskId],
    queryFn: () => superagentApi.getTaskDetail(projectId, activeTaskId!),
    enabled: Boolean(activeTaskId),
  });
  const detail = detailQuery.data;
  const hasWorkspaceContent = Boolean(detail && (detail.plans.length > 0 || detail.workers.length > 0 || detail.artifacts.length > 0));

  useEffect(() => {
    setActiveTaskId(activeTaskId ?? null);
    if (hasWorkspaceContent) setRightOpen(true);
  }, [activeTaskId, hasWorkspaceContent, setActiveTaskId]);

  const handleSnapshot = useCallback((snapshot: TaskDetailResponse) => {
    queryClient.setQueryData(['superagent', projectId, 'task-detail', snapshot.task.id], snapshot);
    void queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'conversations'] });
    if (conv.activeSessionId) {
      void queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'conversation-detail', conv.activeSessionId] });
    }
  }, [conv.activeSessionId, projectId, queryClient]);

  const stream = useTaskEventStream({ projectId, taskId: activeTaskId, onSnapshot: handleSnapshot, reconnectTrigger: streamNonce });

  const refreshAll = useCallback(async () => {
    await Promise.all([
      conv.refetchConversations(),
      conv.activeSessionId ? conv.refetchDetail() : Promise.resolve(),
      activeTaskId ? queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'task-detail', activeTaskId] }) : Promise.resolve(),
    ]);
  }, [activeTaskId, conv, projectId, queryClient]);

  const actions = useWorkbenchActions({
    projectId, activeTaskId, planVersion: detail?.task.current_plan_version,
    pageContext: context, onRefresh: refreshAll, onBumpStream: () => setStreamNonce((n) => n + 1),
  });

  async function handleSend() {
    const trimmed = inputText.trim();
    if (!trimmed) return;
    const knowledgeMode = settings.knowledgeRetrieval ?? 'auto';
    const res = await conv.sendMessage({
      message: trimmed, mode: settings.mode, team_id: settings.teamId ?? null,
      role_model_ids: settings.roleModelIds, max_concurrency: settings.maxConcurrency,
      page_context: context.extra_refs.length || context.resource_type || knowledgeMode !== 'auto'
        ? buildScopedPageContext(context, settings) : undefined,
    });
    if (res) {
      setInputText('');
      if (res.task_created && res.task_id) setRightOpen(true);
    }
  }

  function applyStarterPrompt(prompt: string) {
    if (!inputText.trim()) {
      setInputText(prompt);
      return;
    }
    modal.confirm({
      title: '输入框中已有未发送内容',
      content: '是否使用该任务模板替换当前草稿？选择“取消”将保留你已输入的文字。',
      okText: '替换草稿', cancelText: '保留当前草稿',
      onOk: () => setInputText(prompt),
    });
  }

  const messages = conv.messages;
  const isWelcome = messages.length === 0 && !conv.streaming && !conv.detailError;
  const runningCount = (detail?.workers ?? []).filter((w) => ['running', 'ready', 'review_pending'].includes(w.phase)).length;

  return (
    <div className="atp-chat-workspace" data-right-open={rightOpen && Boolean(detail)}>
      <ConversationSidebar
        conversations={conv.conversations} total={conv.conversationsTotal}
        hasMore={conv.hasMoreConversations} loadingMore={conv.loadingMoreConversations}
        onLoadMore={conv.loadMoreConversations}
        loading={conv.conversationsLoading} error={conv.conversationsError}
        activeSessionId={conv.activeSessionId} searchText={conv.searchText} includeArchived={conv.includeArchived}
        onSearchChange={conv.setSearchText} onToggleIncludeArchived={conv.setIncludeArchived}
        onSelect={(id) => { conv.setActiveSessionId(id); setRightOpen(false); }}
        onCreateNew={() => { conv.setActiveSessionId(null); setRightOpen(false); }}
        onRename={conv.renameConversation} onToggleArchive={conv.toggleArchiveConversation}
        onRetry={() => void conv.refetchConversations()}
      />

      <section className="atp-chat-main" aria-label="SuperAgent 对话区">
        {isWelcome ? (
          <ConversationWelcomeHero
            projectId={projectId} projectName={projectName} organizationId={organizationId}
            value={inputText} onChange={setInputText} settings={settings} onSettingsChange={setSettings}
            extraRefs={context.extra_refs} onAttachRef={addExtraRef} onRemoveRef={removeExtraRef}
            streaming={conv.streaming} turnPhase={conv.turnPhase} hasActiveChatModel={conv.hasActiveChatModel} lastError={conv.lastError}
            onSend={handleSend} onCancelReply={conv.cancelReply} onRetry={conv.retryLastMessage}
            onApplyStarter={applyStarterPrompt}
          />
        ) : (
          <>
            <div className="atp-chat-main-header">
              <Space wrap size={8}>
                <Typography.Title level={5} style={{ margin: 0 }}>{conv.detail?.conversation.title || '新对话'}</Typography.Title>
                {runningCount > 0 ? <Tag color="processing">{runningCount} 个 Worker 运行中</Tag> : null}
              </Space>
              {detail ? (
                <Space size={6}>
                  <Button size="small" type="text" onClick={() => navigate(`/workspace/ai/workbench/${detail.task.id}`)}>全屏工作台</Button>
                  <Button size="small" icon={rightOpen ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />} onClick={() => setRightOpen((p) => !p)}>
                    {rightOpen ? '收起工作区' : '任务工作区'}
                  </Button>
                </Space>
              ) : null}
            </div>

            <div className="atp-chat-main-body">
              {conv.detailError ? (
                <Space style={{ padding: 12 }}>
                  <Typography.Text type="danger">对话详情加载失败，已保留当前会话</Typography.Text>
                  <Button size="small" onClick={() => void conv.refetchDetail()}>重试加载</Button>
                </Space>
              ) : null}
              <ConversationMessageStream
                messages={messages} hasMore={conv.hasMoreMessages} loadingEarlier={conv.loadingEarlier}
                earlierError={conv.earlierError} onLoadEarlier={conv.loadEarlierMessages}
                streaming={conv.streaming} streamDraft={conv.streamDraft}
                nonStreamingNotice={conv.nonStreamingNotice} fallbackNotice={conv.fallbackNotice}
                liveActivities={conv.liveActivities}
                activityHistory={conv.activityHistory} historicalActivitiesByMessageId={conv.historicalActivitiesByMessageId}
                pendingUserText={conv.pendingUserText}
                task={detail?.task} latestPlan={detail?.plans[0]} workers={detail?.workers} humanRequests={detail?.human_requests}
                confirmingPlan={actions.confirmingPlan} respondingReqId={actions.respondingReqId}
                onConfirmPlan={(ver) => void actions.confirmPlan(ver)} onRespondHuman={actions.respondHuman}
                onPauseTask={() => void actions.controlTask('pause')}
                onOpenWorkspaceTab={(tab, artId) => { setActiveTab(tab); if (artId) setSelectedArtifactId(artId); setRightOpen(true); }}
              />
            </div>

            <div className="atp-chat-main-footer">
              <ConversationComposer
                projectId={projectId} organizationId={organizationId} value={inputText} onChange={setInputText}
                settings={settings} onSettingsChange={setSettings} extraRefs={context.extra_refs}
                onAttachRef={addExtraRef} onRemoveRef={removeExtraRef} streaming={conv.streaming}
                turnPhase={conv.turnPhase} hasActiveChatModel={conv.hasActiveChatModel} lastError={conv.lastError}
                onSend={handleSend} onCancelReply={conv.cancelReply} onRetry={conv.retryLastMessage}
                placeholder="继续追问、补充规则或调整任务…"
              />
            </div>
          </>
        )}
      </section>

      {rightOpen && detail ? (
        <aside className="atp-chat-right-pane" aria-label="任务协作工作区">
          <WorkbenchRightPane
            projectId={projectId} detail={detail} liveEvents={stream.events}
            hasOlderEvents={stream.hasOlderEvents} loadingOlder={stream.loadingOlder} onLoadOlderEvents={stream.loadOlderEvents}
            activeTab={activeTab}
            selectedArtifactId={selectedArtifactId} taskActionBusy={actions.taskActionBusy} busyWorkerId={actions.busyWorkerId}
            confirmingPlan={actions.confirmingPlan} revisingPlan={actions.revisingPlan}
            onTabChange={setActiveTab} onSelectArtifact={setSelectedArtifactId}
            onTaskControl={(act) => void actions.controlTask(act)} onControlWorker={(wid, act) => void actions.controlWorker(wid, act)}
            onConfirmPlan={(ver) => void actions.confirmPlan(ver)} onRevisePlan={actions.revisePlan}
            onRefreshAll={() => void refreshAll()}
          />
        </aside>
      ) : null}
    </div>
  );
}
