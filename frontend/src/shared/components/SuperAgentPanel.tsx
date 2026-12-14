/**
 * 全局上下文 SuperAgent 协作侧栏（仅在业务页面可见，在 AI 工作区路由内自动隐藏）：
 * 连接统一持久会话流，支持拖拽调宽/放大/收起、友好上下文名、钉选范围变更确认与显式打开完整工作台。
 */
import { CloseOutlined, ExpandAltOutlined, FullscreenExitOutlined, FullscreenOutlined, PlusOutlined, RobotOutlined } from '@ant-design/icons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Button, Card, Space, Tag, Tooltip, Typography } from 'antd';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { superagentApi, type TaskDetailResponse } from '@/domains/agent-workbench/api/superagentApi';
import { ConversationComposer } from '@/domains/agent-workbench/components/ConversationComposer';
import { ConversationMessageStream } from '@/domains/agent-workbench/components/ConversationMessageStream';
import { knowledgeContextFields, type ComposerAdvancedSettings } from '@/domains/agent-workbench/components/ConversationSettingsPopover';
import { useConversationSession } from '@/domains/agent-workbench/hooks/useConversationSession';
import { useTaskEventStream } from '@/domains/agent-workbench/hooks/useTaskEventStream';
import { useWorkbenchActions } from '@/domains/agent-workbench/hooks/useWorkbenchActions';
import { FriendlyContextBar, buildScopeSignature } from '@/shared/components/FriendlyContextBar';
import { usePageContext } from '@/shared/context/PageContext';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

const QUICK_PROMPTS: Record<string, string[]> = {
  test_case: ['当前选中用例还缺少哪些场景？', '补齐幂等、权限与边界异常用例草稿'],
  api_definition: ['分析所选接口的契约与边界缺口', '生成接口测试用例草稿'],
  script: ['审查当前脚本断言并给出改进建议', '补充异常边界测试函数草稿'],
  knowledge_base: ['梳理核心业务规则并列出关键测试点'],
  default: ['分析当前页面资产的测试覆盖缺口', '针对当前内容给出测试建议'],
};
const DEFAULT_SETTINGS: ComposerAdvancedSettings = { mode: 'auto', roleModelIds: {}, maxConcurrency: 3 };

export function SuperAgentPanel() {
  const { pathname } = useLocation();
  const { projectId, currentProject } = useWorkspace();
  const { panelOpen } = usePageContext();
  const inAiRoute = pathname.startsWith('/workspace/ai') || pathname.startsWith('/workspace/agent-workbench');
  if (!panelOpen || inAiRoute || !projectId || !currentProject) return null;
  return <SuperAgentPanelBody key={projectId} projectId={projectId} projectName={currentProject.name} organizationId={currentProject.organization_id} />;
}

function SuperAgentPanelBody({ projectId, projectName, organizationId }: { projectId: number; projectName: string; organizationId: number }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { context, panelMaximized, handoffDraft, setPanelOpen, setPanelMaximized, setActiveTaskId, clearHandoffDraft, addExtraRef, removeExtraRef } = usePageContext();

  const [settings, setSettings] = useState<ComposerAdvancedSettings>(DEFAULT_SETTINGS);
  const [dockWidth, setDockWidth] = useState(() => {
    const saved = Number(localStorage.getItem('atp_sa_panel_width') || '420');
    return Number.isFinite(saved) && saved >= 320 && saved <= 760 ? saved : 420;
  });
  const [scopeDismissedSig, setScopeDismissedSig] = useState('');
  const [streamNonce, setStreamNonce] = useState(0);
  const resizingRef = useRef(false);

  const conv = useConversationSession({ projectId, scopeKey: 'panel', onTaskCreated: (taskId) => setActiveTaskId(taskId) });
  const inputText = conv.draft;
  const setInputText = conv.setDraft;
  const lastHandoffTsRef = useRef<number>(0);

  useEffect(() => {
    if (handoffDraft && handoffDraft.created_at !== lastHandoffTsRef.current) {
      lastHandoffTsRef.current = handoffDraft.created_at;
      if (handoffDraft.prefilled_prompt) {
        setInputText(handoffDraft.prefilled_prompt);
      }
    }
  }, [handoffDraft, setInputText]);
  const activeTaskId = conv.detail?.conversation.active_task_id ?? undefined;
  const detailQuery = useQuery({
    queryKey: ['superagent', projectId, 'task-detail', activeTaskId],
    queryFn: () => superagentApi.getTaskDetail(projectId, activeTaskId!),
    enabled: Boolean(activeTaskId),
  });
  const detail = detailQuery.data;

  const handleSnapshot = useCallback((snapshot: TaskDetailResponse) => {
    queryClient.setQueryData(['superagent', projectId, 'task-detail', snapshot.task.id], snapshot);
    if (conv.activeSessionId) void queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'conversation-detail', conv.activeSessionId] });
  }, [conv.activeSessionId, projectId, queryClient]);

  useTaskEventStream({ projectId, taskId: activeTaskId, onSnapshot: handleSnapshot, reconnectTrigger: streamNonce });

  const refreshAll = useCallback(async () => {
    await Promise.all([
      conv.activeSessionId ? conv.refetchDetail() : Promise.resolve(),
      activeTaskId ? queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'task-detail', activeTaskId] }) : Promise.resolve(),
    ]);
  }, [activeTaskId, conv, projectId, queryClient]);

  const actions = useWorkbenchActions({
    projectId, activeTaskId, planVersion: detail?.task.current_plan_version,
    pageContext: context, onRefresh: refreshAll, onBumpStream: () => setStreamNonce((n) => n + 1),
  });

  useEffect(() => {
    const onMove = (e: PointerEvent) => {
      if (!resizingRef.current) return;
      const next = Math.min(760, Math.max(320, window.innerWidth - e.clientX));
      setDockWidth(next);
      localStorage.setItem('atp_sa_panel_width', String(Math.round(next)));
    };
    const onUp = () => { resizingRef.current = false; };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    return () => { window.removeEventListener('pointermove', onMove); window.removeEventListener('pointerup', onUp); };
  }, []);

  async function handleSend() {
    const trimmed = inputText.trim();
    if (!trimmed) return;
    const pinned = conv.detail?.conversation.pinned_context_json;
    const effectiveCtx = pinned && Object.keys(pinned).length > 0 && scopeDismissedSig === buildScopeSignature(context) ? pinned : { ...context };
    const handoffFields = handoffDraft
      ? { handoff_action_key: handoffDraft.action_key, handoff_manifest_digest: handoffDraft.manifest_digest }
      : {};
    const res = await conv.sendMessage({
      message: trimmed, mode: settings.mode, team_id: settings.teamId ?? null, role_model_ids: settings.roleModelIds,
      max_concurrency: settings.maxConcurrency,
      page_context: { ...effectiveCtx, ...knowledgeContextFields(settings), ...handoffFields },
    });
    if (res) {
      setInputText('');
      if (handoffDraft) clearHandoffDraft();
    }
  }

  const messages = conv.messages;
  const suggestions = QUICK_PROMPTS[context.resource_type ?? 'default'] ?? QUICK_PROMPTS.default;
  const currentSig = buildScopeSignature(context);
  const runningWorkers = (detail?.workers ?? []).filter((w) => ['running', 'ready', 'review_pending'].includes(w.phase));
  const drafts = detail?.artifacts ?? [];

  return (
    <aside
      className="atp-assistant-dock" data-maximized={panelMaximized}
      style={panelMaximized ? undefined : { width: dockWidth, flexBasis: dockWidth }}
      aria-label="SuperAgent 上下文助手"
    >
      <div className="atp-assistant-resize-handle" role="separator" aria-orientation="vertical" aria-label="拖拽调整助手面板宽度" onPointerDown={() => { resizingRef.current = true; }} />
      <div className="atp-assistant-header">
        <Space size={6}><RobotOutlined style={{ color: 'var(--atp-brand)' }} /><Typography.Text strong>SuperAgent</Typography.Text></Space>
        <Space size={2}>
          <Tooltip title="新建上下文对话">
            <Button size="small" type="text" aria-label="新建助手对话" icon={<PlusOutlined />} onClick={() => conv.setActiveSessionId(null)} />
          </Tooltip>
          <Tooltip title="打开完整工作台">
            <Button size="small" type="text" aria-label="打开完整工作台" icon={<ExpandAltOutlined />} onClick={() => navigate(activeTaskId ? `/workspace/ai/workbench/${activeTaskId}` : '/workspace/ai/new')} />
          </Tooltip>
          <Button size="small" type="text" aria-label={panelMaximized ? '还原助手宽度' : '放大助手面板'} icon={panelMaximized ? <FullscreenExitOutlined /> : <FullscreenOutlined />} onClick={() => setPanelMaximized(!panelMaximized)} />
          <Button size="small" type="text" aria-label="收起 SuperAgent 面板" icon={<CloseOutlined />} onClick={() => setPanelOpen(false)} />
        </Space>
      </div>

      <div className="atp-assistant-body">
        <FriendlyContextBar
          projectName={projectName} currentContext={context} pinnedContext={conv.detail?.conversation.pinned_context_json}
          hasActiveMessages={messages.length > 0} scopeDismissed={scopeDismissedSig === currentSig}
          onSyncScope={() => { if (conv.activeSessionId && conv.detail) void conv.updatePinnedContext(conv.activeSessionId, { ...context }, conv.detail.conversation.revision); }}
          onStartScopedChat={() => { conv.setActiveSessionId(null); setScopeDismissedSig(''); }}
          onKeepPinned={() => setScopeDismissedSig(currentSig)}
        />

        {messages.length === 0 && !conv.streaming ? (
          <div className="atp-panel-welcome">
            <Typography.Text type="secondary" style={{ fontSize: 13 }}>直接针对当前页面内容提问或生成草稿，对话会持续保留且不离开当前业务页。</Typography.Text>
            <Space wrap size={6} style={{ marginTop: 10 }}>
              {suggestions.map((item) => <Button key={item} size="small" onClick={() => setInputText(item)}>{item}</Button>)}
            </Space>
          </div>
        ) : (
          <ConversationMessageStream
            compact messages={messages} hasMore={conv.hasMoreMessages} loadingEarlier={conv.loadingEarlier}
            earlierError={conv.earlierError} onLoadEarlier={conv.loadEarlierMessages}
            streaming={conv.streaming} streamDraft={conv.streamDraft}
            nonStreamingNotice={conv.nonStreamingNotice} fallbackNotice={conv.fallbackNotice}
            liveActivities={conv.liveActivities}
            activityHistory={conv.activityHistory} historicalActivitiesByMessageId={conv.historicalActivitiesByMessageId}
            pendingUserText={conv.pendingUserText}
            task={detail?.task} latestPlan={detail?.plans[0]} workers={detail?.workers} humanRequests={detail?.human_requests}
            confirmingPlan={actions.confirmingPlan} respondingReqId={actions.respondingReqId}
            onConfirmPlan={(ver) => void actions.confirmPlan(ver)} onRespondHuman={actions.respondHuman}
            onOpenWorkspaceTab={(tab, artId) => {
              if (!activeTaskId) return;
              const qs = new URLSearchParams({ tab });
              if (artId) qs.set('artifactId', String(artId));
              navigate(`/workspace/ai/workbench/${activeTaskId}?${qs.toString()}`);
            }}
          />
        )}

        {(runningWorkers.length > 0 || drafts.length > 0) && activeTaskId ? (
          <Card size="small" className="atp-panel-draft-card">
            <Space direction="vertical" size={6} className="atp-full-width">
              <Space wrap size={6}>
                {runningWorkers.length > 0 ? <Tag color="processing">{runningWorkers.length} 个 Worker 执行中</Tag> : null}
                {drafts.length > 0 ? <Tag color="blue">{drafts.length} 份候选草稿</Tag> : null}
              </Space>
              <Space wrap size={8}>
                {drafts[0] ? (
                  <Button size="small" type="primary" ghost onClick={() => navigate(`/workspace/ai/workbench/${activeTaskId}?tab=artifacts&artifactId=${drafts[0].id}`)}>审阅草稿</Button>
                ) : null}
                <Button size="small" type="link" style={{ padding: 0 }} onClick={() => navigate(`/workspace/ai/workbench/${activeTaskId}`)}>打开完整工作台</Button>
              </Space>
            </Space>
          </Card>
        ) : null}
      </div>

      <div className="atp-assistant-footer">
        <ConversationComposer
          compact projectId={projectId} organizationId={organizationId} value={inputText} onChange={setInputText}
          settings={settings} onSettingsChange={setSettings} extraRefs={context.extra_refs} onAttachRef={addExtraRef} onRemoveRef={removeExtraRef}
          streaming={conv.streaming} turnPhase={conv.turnPhase} hasActiveChatModel={conv.hasActiveChatModel} lastError={conv.lastError}
          onSend={handleSend} onCancelReply={conv.cancelReply} onRetry={conv.retryLastMessage}
          placeholder="继续追问或基于当前内容生成草稿…" ariaLabel="向 SuperAgent 上下文助手提问"
        />
      </div>
    </aside>
  );
}
