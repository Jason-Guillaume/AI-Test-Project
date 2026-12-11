/**
 * SuperAgent 轮次游标断线重连与历史活动事件 Hook：
 * - 页面刷新或切换会话返回后，自动发现后端仍在运行的轮次并接入 GET turns/{cid}/events/stream；
 * - 携带 after_id / Last-Event-ID 续接，处理 cursor.expired 快照重置、turn.snapshot 恢复与 event_id 去重；
 * - 暴露按 assistant_message_id 聚合的历史活动记录，支持重新打开历史会话查看 Tool/Skill/MCP/委派轨迹。
 */
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef } from 'react';
import {
  conversationApi, ConversationStreamError, type ConversationStreamDone,
} from '../api/conversationApi';
import {
  ACTIVE_TURN_PHASES, buildHistoricalActivitiesByMessage, clearStoredTurnCursor,
  conversationReconnectApi, findActiveTurn, readStoredTurnCursor, streamTurnReconnect,
  writeStoredTurnCursor,
} from '../api/conversationReconnectApi';
import {
  createRequestToken, isCurrentRequestToken, type RequestOwnershipToken,
} from '../api/conversationStateHelpers';
import {
  INITIAL_STREAM_DRAFT_STATE, reconcileStreamDraft, reduceLiveActivityDedup,
  type LiveActivityItem, type StreamDraftState,
} from '../api/sseActivityReducer';
import { AuthExpiredError } from '@/shared/api/httpClient';

const MAX_RECONNECT_ATTEMPTS = 3;

interface UseConversationTurnEventsParams {
  projectId: number;
  activeSessionId: number | null;
  activeRequestRef: React.MutableRefObject<RequestOwnershipToken | null>;
  activeTurnRef: React.MutableRefObject<{ sessionId: number; clientMessageId: string } | null>;
  unmountedRef: React.MutableRefObject<boolean>;
  seenEventIdsRef: React.MutableRefObject<Set<string>>;
  setStreaming: React.Dispatch<React.SetStateAction<boolean>>;
  setTurnPhase: React.Dispatch<React.SetStateAction<'idle' | 'accepted' | 'running' | 'reconnecting' | 'failed'>>;
  setDraftStateStream: React.Dispatch<React.SetStateAction<StreamDraftState>>;
  setLiveActivities: React.Dispatch<React.SetStateAction<LiveActivityItem[]>>;
  setPendingUserText: React.Dispatch<React.SetStateAction<string>>;
  setLastError: React.Dispatch<React.SetStateAction<{ code: string; message: string } | null>>;
  onTaskCreated?: (taskId: number) => void;
  onFinishTurn: (sid: number, result: ConversationStreamDone, isOwned: () => boolean) => Promise<ConversationStreamDone>;
}

export function useConversationTurnEvents(params: UseConversationTurnEventsParams) {
  const {
    projectId, activeSessionId, activeRequestRef, activeTurnRef, unmountedRef, seenEventIdsRef,
    setStreaming, setTurnPhase, setDraftStateStream, setLiveActivities, setPendingUserText,
    setLastError, onTaskCreated, onFinishTurn,
  } = params;
  const queryClient = useQueryClient();
  const autoAttachedTurnRef = useRef<string | null>(null);

  const eventsQuery = useQuery({
    queryKey: ['superagent', projectId, 'conversation-events', activeSessionId],
    queryFn: () => conversationReconnectApi.getSessionEvents(projectId, activeSessionId!),
    enabled: Boolean(activeSessionId),
    staleTime: 10_000,
  });

  const historicalActivitiesByMessageId = useMemo(
    () => buildHistoricalActivitiesByMessage(eventsQuery.data),
    [eventsQuery.data],
  );

  const attachToTurn = useCallback(async (
    sessionId: number,
    clientMessageId: string,
    opts?: { preserveLive?: boolean; initialAfterId?: number },
  ): Promise<ConversationStreamDone | null> => {
    const token = createRequestToken(projectId, sessionId);
    activeRequestRef.current = token;
    activeTurnRef.current = { sessionId, clientMessageId };
    if (!opts?.preserveLive) {
      seenEventIdsRef.current = new Set();
      setLiveActivities([]);
      setDraftStateStream(INITIAL_STREAM_DRAFT_STATE);
    }
    setStreaming(true);
    setTurnPhase('reconnecting');
    setLastError(null);
    const isOwned = () => !unmountedRef.current && isCurrentRequestToken(activeRequestRef.current, token);
    let cursor = opts?.initialAfterId ?? readStoredTurnCursor(projectId, sessionId, clientMessageId);

    try {
      for (let attempt = 0; attempt <= MAX_RECONNECT_ATTEMPTS; attempt += 1) {
        if (!isOwned()) return null;
        try {
          const result = await streamTurnReconnect(
            projectId, sessionId, clientMessageId,
            { afterId: cursor, lastEventId: cursor > 0 ? cursor : null },
            {
              onCursorExpired: (exp) => {
                if (!isOwned()) return;
                seenEventIdsRef.current = new Set();
                setLiveActivities([]);
                setDraftStateStream((prev) => reconcileStreamDraft(prev, 'cursor.expired', {}));
                if (typeof exp.latest_event_id === 'number') {
                  cursor = exp.latest_event_id;
                  writeStoredTurnCursor(projectId, sessionId, clientMessageId, cursor);
                }
              },
              onSnapshot: (snap) => {
                if (!isOwned()) return;
                setTurnPhase(ACTIVE_TURN_PHASES.has(snap.phase) ? 'running' : 'reconnecting');
                setDraftStateStream((prev) => reconcileStreamDraft(prev, 'turn.snapshot', snap as unknown as Record<string, unknown>));
                if (typeof snap.latest_event_id === 'number' && snap.latest_event_id > cursor) {
                  cursor = snap.latest_event_id;
                  writeStoredTurnCursor(projectId, sessionId, clientMessageId, cursor);
                }
              },
              onToken: (text) => {
                if (isOwned()) { setTurnPhase('running'); setDraftStateStream((p) => ({ ...p, text, nonStreamingNotice: null })); }
              },
              onEnvelope: (env, numCursor) => {
                if (!isOwned()) return;
                setTurnPhase('running');
                if (typeof numCursor === 'number' && numCursor > cursor) {
                  cursor = numCursor;
                  writeStoredTurnCursor(projectId, sessionId, clientMessageId, cursor);
                }
                setDraftStateStream((prev) => reconcileStreamDraft(prev, env.event_type, env.payload, env.attempt_id));
                setLiveActivities((prev) => reduceLiveActivityDedup(prev, env, seenEventIdsRef.current));
              },
              onTaskCreated: (info) => { if (isOwned()) onTaskCreated?.(info.task_id); },
            },
            token.controller.signal,
          );
          clearStoredTurnCursor(projectId, sessionId, clientMessageId);
          return isOwned() ? await onFinishTurn(sessionId, result, isOwned) : null;
        } catch (err) {
          if (!isOwned()) return null;
          if (err instanceof AuthExpiredError) {
            setTurnPhase('failed'); setLastError({ code: err.code, message: err.message }); return null;
          }
          const code = err instanceof ConversationStreamError ? err.code : 'STREAM_INTERRUPTED';
          const msg = err instanceof ConversationStreamError ? err.message : '连接中断，正在尝试重新订阅';
          if (code !== 'STREAM_INTERRUPTED' && !code.startsWith('HTTP_5')) {
            setTurnPhase('failed'); setLastError({ code, message: msg });
            void queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'conversation-events', sessionId] });
            return null;
          }
          const snap = await conversationApi.getTurnStatus(projectId, sessionId, clientMessageId).catch(() => null);
          if (!isOwned()) return null;
          if (snap?.phase === 'completed' && snap.result) {
            clearStoredTurnCursor(projectId, sessionId, clientMessageId);
            return onFinishTurn(sessionId, snap.result, isOwned);
          }
          if (snap && !ACTIVE_TURN_PHASES.has(snap.phase)) {
            clearStoredTurnCursor(projectId, sessionId, clientMessageId);
            setTurnPhase(snap.phase === 'cancelled' ? 'idle' : 'failed');
            if (snap.phase === 'failed') {
              setLastError({ code: snap.error_code || 'TURN_INTERRUPTED', message: snap.error_message || '本轮执行已中断，请核对已产生结果后按需重试' });
            }
            void queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'conversation-detail', sessionId] });
            void queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'conversation-events', sessionId] });
            return null;
          }
          if (attempt >= MAX_RECONNECT_ATTEMPTS) {
            setTurnPhase('reconnecting'); setLastError({ code: 'STREAM_INTERRUPTED', message: '网络连接多次中断，后台可能仍在执行，可点击刷新重连' });
            return null;
          }
          setTurnPhase('reconnecting');
          await new Promise((resolve) => setTimeout(resolve, 600 * (attempt + 1)));
        }
      }
      return null;
    } finally {
      if (!unmountedRef.current && activeRequestRef.current?.requestId === token.requestId) {
        activeRequestRef.current = null; activeTurnRef.current = null;
        setStreaming(false); setDraftStateStream(INITIAL_STREAM_DRAFT_STATE); setPendingUserText('');
      }
    }
  }, [
    activeRequestRef, activeTurnRef, onFinishTurn, onTaskCreated, projectId, queryClient,
    seenEventIdsRef, setDraftStateStream, setLastError, setLiveActivities, setPendingUserText,
    setStreaming, setTurnPhase, unmountedRef,
  ]);

  useEffect(() => {
    autoAttachedTurnRef.current = null;
  }, [projectId, activeSessionId]);

  // 页面刷新或切回会话后，自动发现并重连后端正在运行的轮次
  useEffect(() => {
    if (!activeSessionId || activeRequestRef.current) return;
    const activeTurn = findActiveTurn(eventsQuery.data?.turns);
    if (!activeTurn) return;
    const key = `${activeSessionId}:${activeTurn.client_message_id}`;
    if (autoAttachedTurnRef.current === key) return;
    autoAttachedTurnRef.current = key;
    void attachToTurn(activeSessionId, activeTurn.client_message_id);
  }, [activeRequestRef, activeSessionId, attachToTurn, eventsQuery.data?.turns]);

  return {
    historicalActivitiesByMessageId,
    attachToTurn,
    refetchEvents: eventsQuery.refetch,
  };
}
