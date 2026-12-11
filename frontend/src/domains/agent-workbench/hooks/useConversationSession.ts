/**
 * SuperAgent 三入口共享会话生命周期 Hook：
 * 消费 SSE 事件信封、断流切入游标重连、刷新/切回自动恢复运行中轮次，并严格区分停止执行与关闭观察流。
 */
import { useQueryClient } from '@tanstack/react-query';
import { App } from 'antd';
import { useCallback, useEffect, useRef, useState } from 'react';
import { conversationApi, ConversationStreamError, streamConversationMessage, type ConversationSendPayload, type ConversationStreamDone } from '../api/conversationApi';
import { clearStoredTurnCursor, writeStoredTurnCursor } from '../api/conversationReconnectApi';
import { createRequestToken, generateClientMessageId, isCurrentRequestToken, readStoredDraft, readStoredSessionId, writeStoredDraft, writeStoredSessionId, type RequestOwnershipToken } from '../api/conversationStateHelpers';
import { INITIAL_STREAM_DRAFT_STATE, reconcileStreamDraft, reduceLiveActivityDedup, type LiveActivityItem, type StreamDraftState } from '../api/sseActivityReducer';
import { extractNumericCursor } from '../api/sseFrameParser';
import { createThrottledBuffer } from '../api/streamThrottle';
import { useConversationHistory } from './useConversationHistory';
import { useConversationList } from './useConversationList';
import { useConversationTurnEvents } from './useConversationTurnEvents';
import { AuthExpiredError, getErrorMessage } from '@/shared/api/httpClient';

export type ConversationTurnPhase = 'idle' | 'accepted' | 'running' | 'reconnecting' | 'failed';

interface UseConversationSessionOptions {
  projectId: number; scopeKey: 'home' | 'workbench' | 'panel'; initialSessionId?: number | null;
  onTaskCreated?: (taskId: number) => void; onAfterSend?: (result: ConversationStreamDone) => void | Promise<void>;
}

export function useConversationSession({
  projectId, scopeKey, initialSessionId = null, onTaskCreated, onAfterSend,
}: UseConversationSessionOptions) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [activeSessionId, setActiveSessionIdState] = useState<number | null>(() => initialSessionId ?? readStoredSessionId(projectId, scopeKey));
  const [draft, setDraftState] = useState(() => readStoredDraft(projectId, scopeKey, initialSessionId ?? readStoredSessionId(projectId, scopeKey)));
  const [streaming, setStreaming] = useState(false);
  const [turnPhase, setTurnPhase] = useState<ConversationTurnPhase>('idle');
  const [draftState, setDraftStateStream] = useState<StreamDraftState>(INITIAL_STREAM_DRAFT_STATE);
  const [liveActivities, setLiveActivities] = useState<LiveActivityItem[]>([]);
  const [pendingUserText, setPendingUserText] = useState('');
  const [lastError, setLastError] = useState<{ code: string; message: string } | null>(null);

  const activeRequestRef = useRef<RequestOwnershipToken | null>(null);
  const activeTurnRef = useRef<{ sessionId: number; clientMessageId: string } | null>(null);
  const lastPayloadRef = useRef<ConversationSendPayload | null>(null);
  const seenEventIdsRef = useRef<Set<string>>(new Set());
  const lastCursorRef = useRef<number>(0);
  const unmountedRef = useRef(false);
  const draftBufRef = useRef(createThrottledBuffer<StreamDraftState>(INITIAL_STREAM_DRAFT_STATE, (v) => {
    if (!unmountedRef.current) setDraftStateStream(v);
  }, 50));

  useEffect(() => {
    unmountedRef.current = false;
    const buf = draftBufRef.current;
    return () => {
      unmountedRef.current = true; buf.cancel();
      activeRequestRef.current?.controller.abort(); activeRequestRef.current = null; activeTurnRef.current = null;
    };
  }, []);

  const resetTransient = useCallback((nextSessionId: number | null) => {
    draftBufRef.current.reset(INITIAL_STREAM_DRAFT_STATE);
    activeRequestRef.current?.controller.abort(); activeRequestRef.current = null; activeTurnRef.current = null;
    lastPayloadRef.current = null; seenEventIdsRef.current = new Set(); lastCursorRef.current = 0;
    setStreaming(false); setTurnPhase('idle'); setDraftStateStream(INITIAL_STREAM_DRAFT_STATE);
    setLiveActivities([]); setPendingUserText(''); setLastError(null);
    setDraftState(readStoredDraft(projectId, scopeKey, nextSessionId));
  }, [projectId, scopeKey]);

  useEffect(() => {
    const targetId = initialSessionId ?? readStoredSessionId(projectId, scopeKey);
    resetTransient(targetId); setActiveSessionIdState(targetId);
  }, [projectId, scopeKey, initialSessionId, resetTransient]);

  const setActiveSessionId = useCallback((id: number | null) => {
    resetTransient(id); setActiveSessionIdState(id); writeStoredSessionId(projectId, scopeKey, id);
  }, [projectId, scopeKey, resetTransient]);

  const clearInvalidSession = useCallback(() => setActiveSessionId(null), [setActiveSessionId]);
  const setDraft = useCallback((next: string) => {
    setDraftState(next); writeStoredDraft(projectId, scopeKey, activeSessionId, next);
  }, [activeSessionId, projectId, scopeKey]);

  const listState = useConversationList(projectId);
  const history = useConversationHistory(projectId, activeSessionId, clearInvalidSession);

  const invalidateAll = useCallback(async (sid?: number | null) => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'conversations'] }),
      sid ? queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'conversation-detail', sid] }) : Promise.resolve(),
      sid ? queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'conversation-events', sid] }) : Promise.resolve(),
      queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'tasks'] }),
    ]);
  }, [projectId, queryClient]);

  const finishTurn = useCallback(async (sid: number, result: ConversationStreamDone, isOwned: () => boolean) => {
    setDraftState(''); writeStoredDraft(projectId, scopeKey, sid, ''); lastPayloadRef.current = null; setTurnPhase('idle');
    await invalidateAll(sid);
    if (isOwned()) await onAfterSend?.(result);
    return result;
  }, [invalidateAll, onAfterSend, projectId, scopeKey]);

  const turnEvents = useConversationTurnEvents({
    projectId, activeSessionId, activeRequestRef, activeTurnRef, unmountedRef, seenEventIdsRef,
    setStreaming, setTurnPhase, setDraftStateStream, setLiveActivities, setPendingUserText,
    setLastError, onTaskCreated, onFinishTurn: finishTurn,
  });

  const sendMessage = useCallback(async (payload: ConversationSendPayload): Promise<ConversationStreamDone | null> => {
    const trimmed = payload.message.trim();
    if (!trimmed || activeRequestRef.current) return null;
    const clientMsgId = payload.client_message_id || generateClientMessageId();
    const requestPayload: ConversationSendPayload = { ...payload, message: trimmed, client_message_id: clientMsgId };
    const token = createRequestToken(projectId, activeSessionId);
    activeRequestRef.current = token; lastPayloadRef.current = requestPayload;
    seenEventIdsRef.current = new Set(); lastCursorRef.current = 0;
    draftBufRef.current.reset(INITIAL_STREAM_DRAFT_STATE);
    setStreaming(true); setTurnPhase('accepted'); setDraftStateStream(INITIAL_STREAM_DRAFT_STATE);
    setLiveActivities([]); setPendingUserText(trimmed); setLastError(null);
    const isOwned = () => !unmountedRef.current && isCurrentRequestToken(activeRequestRef.current, token);
    let sid = token.sessionId;
    let handedOff = false;
    try {
      if (!sid) {
        const created = await conversationApi.create(projectId, { title: trimmed.slice(0, 60), page_context: payload.page_context ?? undefined, pinned_context: payload.page_context ?? undefined });
        if (!isOwned()) return null;
        sid = created.id; setActiveSessionIdState(sid); writeStoredSessionId(projectId, scopeKey, sid); writeStoredDraft(projectId, scopeKey, null, '');
      }
      activeTurnRef.current = { sessionId: sid, clientMessageId: clientMsgId };
      const result = await streamConversationMessage(projectId, sid, requestPayload, {
        onAccepted: (info) => {
          if (!isOwned()) return;
          activeTurnRef.current = { sessionId: sid!, clientMessageId: info.client_message_id || clientMsgId };
          setTurnPhase('running'); setDraftState(''); writeStoredDraft(projectId, scopeKey, sid, '');
        },
        onToken: (text) => { if (isOwned()) { setTurnPhase('running'); draftBufRef.current.push((p) => ({ ...p, text, nonStreamingNotice: null })); } },
        onEnvelope: (env) => {
          if (!isOwned()) return;
          setTurnPhase('running');
          const numCur = typeof env.cursor === 'number' ? env.cursor : extractNumericCursor(env);
          if (typeof numCur === 'number' && numCur > lastCursorRef.current) {
            lastCursorRef.current = numCur;
            if (sid) writeStoredTurnCursor(projectId, sid, activeTurnRef.current?.clientMessageId || clientMsgId, numCur);
          }
          draftBufRef.current.push((prev) => reconcileStreamDraft(prev, env.event_type, env.payload, env.attempt_id));
          setLiveActivities((prev) => reduceLiveActivityDedup(prev, env, seenEventIdsRef.current));
        },
        onTaskCreated: (info) => { if (isOwned()) onTaskCreated?.(info.task_id); },
      }, token.controller.signal);
      draftBufRef.current.flush(); clearStoredTurnCursor(projectId, sid, clientMsgId);
      return isOwned() ? await finishTurn(sid, result, isOwned) : null;
    } catch (cause) {
      if (!isOwned()) return null;
      draftBufRef.current.flush();
      if (cause instanceof AuthExpiredError) { setTurnPhase('failed'); setLastError({ code: cause.code, message: cause.message }); return null; }
      const code = cause instanceof ConversationStreamError ? cause.code : 'SEND_FAILED';
      const msg = cause instanceof ConversationStreamError ? cause.message : getErrorMessage(cause);
      const targetCid = activeTurnRef.current?.clientMessageId || clientMsgId;
      if (code === 'STREAM_INTERRUPTED' && sid && targetCid) { handedOff = true; return turnEvents.attachToTurn(sid, targetCid, { preserveLive: true, initialAfterId: lastCursorRef.current }); }
      setTurnPhase('failed'); setLastError({ code, message: msg }); return null;
    } finally {
      if (!handedOff && !unmountedRef.current && activeRequestRef.current?.requestId === token.requestId) {
        activeRequestRef.current = null; activeTurnRef.current = null;
        setStreaming(false); setDraftStateStream(INITIAL_STREAM_DRAFT_STATE); setPendingUserText('');
      }
    }
  }, [activeSessionId, finishTurn, onTaskCreated, projectId, scopeKey, turnEvents]);

  const cancelReply = useCallback(() => {
    const current = activeRequestRef.current; const turn = activeTurnRef.current;
    if (!current && !turn) return;
    activeRequestRef.current = null; activeTurnRef.current = null; current?.controller.abort();
    setStreaming(false); setTurnPhase('idle'); setDraftStateStream(INITIAL_STREAM_DRAFT_STATE); setPendingUserText('');
    if (!turn) { message.info('已停止当前回复（后台协作任务不受影响）'); return; }
    clearStoredTurnCursor(projectId, turn.sessionId, turn.clientMessageId);
    void conversationApi.cancelTurn(projectId, turn.sessionId, turn.clientMessageId)
      .then((res) => { message.info(res.already_completed ? '本轮回复已完成，正在同步最终消息' : '已向服务端停止当前回复（后台协作任务不受影响）'); return invalidateAll(turn.sessionId); })
      .catch(() => message.info('已停止当前回复流（后台协作任务不受影响）'));
  }, [invalidateAll, message, projectId]);

  const updateMeta = useCallback(async (sessionId: number, patch: Parameters<typeof conversationApi.update>[2], toast?: string, archiveHide?: boolean) => {
    const updated = await conversationApi.update(projectId, sessionId, patch);
    if (archiveHide && activeSessionId === sessionId && !listState.includeArchived) setActiveSessionId(null);
    await invalidateAll(sessionId);
    if (toast) message.success(toast);
    return updated;
  }, [activeSessionId, invalidateAll, listState.includeArchived, message, projectId, setActiveSessionId]);

  return {
    activeSessionId, setActiveSessionId, ...listState, draft, setDraft, ...history,
    streaming, turnPhase, streamDraft: draftState.text, nonStreamingNotice: draftState.nonStreamingNotice,
    fallbackNotice: draftState.fallbackNotice, liveActivities, pendingUserText, lastError,
    historicalActivitiesByMessageId: turnEvents.historicalActivitiesByMessageId,
    clearError: () => setLastError(null), hasActiveChatModel: history.detail?.has_active_chat_model ?? true,
    sendMessage, cancelReply,
    retryLastMessage: () => (lastPayloadRef.current ? sendMessage(lastPayloadRef.current) : (activeSessionId ? turnEvents.refetchEvents() : Promise.resolve(null))),
    renameConversation: (sid: number, title: string, rev?: number) => updateMeta(sid, { title, expected_revision: rev }, '对话已重命名'),
    toggleArchiveConversation: (sid: number, archived: boolean, rev?: number) => updateMeta(sid, { status: archived ? 'archived' : 'active', expected_revision: rev }, archived ? '对话已归档' : '对话已恢复', archived),
    updatePinnedContext: (sid: number, pinned: Record<string, unknown>, rev?: number) => updateMeta(sid, { pinned_context: pinned, expected_revision: rev }),
  };
}
