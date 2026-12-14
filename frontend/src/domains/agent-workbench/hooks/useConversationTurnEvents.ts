/**
 * SuperAgent 轮次游标断线重连与历史活动事件 Hook。
 */
import { useInfiniteQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef } from 'react';
import type { ConversationStreamDone } from '../api/conversationApi';
import {
  ACTIVE_TURN_PHASES, clearStoredTurnCursor, fetchSessionEventsPage, findActiveTurn,
  projectActivityPages, readStoredTurnCursor, reconcileReconnectFailure,
  resolveNextEventsPageParam, streamTurnReconnect, TurnStreamRotateError,
  writeStoredTurnCursor,
} from '../api/conversationReconnectApi';
import { createRequestToken, isCurrentRequestToken, type RequestOwnershipToken } from '../api/conversationStateHelpers';
import { INITIAL_STREAM_DRAFT_STATE, reconcileStreamDraft, reduceLiveActivityDedup, type LiveActivityItem, type StreamDraftState } from '../api/sseActivityReducer';
import { INITIAL_EVENTS_PAGE_PARAM } from '../api/sseFrameParser';

const MAX_RECONNECT_ATTEMPTS = 3;
const MAX_STREAM_ROTATIONS = 60;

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

  const eventsQuery = useInfiniteQuery({
    queryKey: ['superagent', projectId, 'conversation-events', activeSessionId],
    initialPageParam: INITIAL_EVENTS_PAGE_PARAM,
    queryFn: ({ pageParam }) => fetchSessionEventsPage(projectId, activeSessionId!, pageParam),
    getNextPageParam: (page, _pages, lastPageParam) => resolveNextEventsPageParam(page, lastPageParam),
    enabled: Boolean(activeSessionId),
    staleTime: 0,
  });

  const historicalActivitiesByMessageId = useMemo(
    () => projectActivityPages(eventsQuery.data?.pages),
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
    const invalidate = (kind: 'conversation-detail' | 'conversation-events') => {
      void queryClient.invalidateQueries({ queryKey: ['superagent', projectId, kind, sessionId] });
    };
    let cursor = opts?.initialAfterId ?? (opts?.preserveLive ? readStoredTurnCursor(projectId, sessionId, clientMessageId) : 0);

    try {
      let attempt = 0;
      let rotations = 0;
      while (attempt <= MAX_RECONNECT_ATTEMPTS && rotations <= MAX_STREAM_ROTATIONS) {
        if (!isOwned()) return null;
        try {
          const result = await streamTurnReconnect(
            projectId, sessionId, clientMessageId,
            { afterId: cursor, lastEventId: cursor > 0 ? cursor : null },
            {
              onCursorExpired: () => {
                if (!isOwned()) return;
                seenEventIdsRef.current = new Set(); setLiveActivities([]); cursor = 0;
                setDraftStateStream((prev) => reconcileStreamDraft(prev, 'cursor.expired', {}));
                clearStoredTurnCursor(projectId, sessionId, clientMessageId);
              },
              onSnapshot: (snap) => {
                if (!isOwned()) return;
                setTurnPhase(ACTIVE_TURN_PHASES.has(snap.phase) ? 'running' : 'reconnecting');
                setDraftStateStream((prev) => reconcileStreamDraft(prev, 'turn.snapshot', snap as unknown as Record<string, unknown>));
              },
              onToken: (text) => { if (isOwned()) { setTurnPhase('running'); setDraftStateStream((p) => ({ ...p, text, nonStreamingNotice: null })); } },
              onEnvelope: (env, numCursor) => {
                if (!isOwned()) return;
                setTurnPhase('running');
                if (typeof numCursor === 'number' && numCursor > cursor) {
                  cursor = numCursor; writeStoredTurnCursor(projectId, sessionId, clientMessageId, cursor);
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
          if (err instanceof TurnStreamRotateError) {
            if (err.afterId > cursor) { cursor = err.afterId; writeStoredTurnCursor(projectId, sessionId, clientMessageId, cursor); }
            rotations += 1; setTurnPhase('reconnecting'); continue;
          }
          const outcome = await reconcileReconnectFailure(projectId, sessionId, clientMessageId, err, attempt, MAX_RECONNECT_ATTEMPTS);
          if (!isOwned()) return null;
          if (outcome.action === 'complete') { clearStoredTurnCursor(projectId, sessionId, clientMessageId); return onFinishTurn(sessionId, outcome.result, isOwned); }
          if (outcome.action === 'cancelled') {
            clearStoredTurnCursor(projectId, sessionId, clientMessageId); setTurnPhase('idle');
            invalidate('conversation-detail'); invalidate('conversation-events'); return null;
          }
          if (outcome.action === 'fail') {
            if (outcome.invalidateDetail) { clearStoredTurnCursor(projectId, sessionId, clientMessageId); invalidate('conversation-detail'); }
            if (outcome.invalidateEvents) invalidate('conversation-events');
            setTurnPhase(outcome.phase); setLastError({ code: outcome.code, message: outcome.message }); return null;
          }
          attempt += 1; setTurnPhase('reconnecting');
          await new Promise((resolve) => setTimeout(resolve, outcome.delayMs));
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

  useEffect(() => { autoAttachedTurnRef.current = null; }, [projectId, activeSessionId]);

  useEffect(() => {
    if (!activeSessionId || activeRequestRef.current) return;
    const activeTurn = findActiveTurn(eventsQuery.data?.pages[0].turns);
    if (!activeTurn) return;
    const key = `${activeSessionId}:${activeTurn.client_message_id}`;
    if (autoAttachedTurnRef.current === key) return;
    autoAttachedTurnRef.current = key;
    void attachToTurn(activeSessionId, activeTurn.client_message_id);
  }, [activeRequestRef, activeSessionId, attachToTurn, eventsQuery.data?.pages, eventsQuery.dataUpdatedAt]);

  return {
    activityHistory: eventsQuery.hasNextPage ? {
      loading: eventsQuery.isFetchingNextPage, failed: eventsQuery.isFetchNextPageError,
      load: () => void eventsQuery.fetchNextPage({ cancelRefetch: false }),
    } : undefined,
    historicalActivitiesByMessageId,
    attachToTurn,
    refetchEvents: () => { autoAttachedTurnRef.current = null; return eventsQuery.refetch(); },
  };
}
