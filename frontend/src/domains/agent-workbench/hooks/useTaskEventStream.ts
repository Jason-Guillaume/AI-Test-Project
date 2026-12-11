/**
 * SuperAgent 持久化游标 SSE 实时事件流 Hook：
 * - 首次加载拉取最新有界尾部窗口（tail=true, limit=200），支持 loadOlderEvents(before_id) 向前翻页；
 * - 按 sequence/event_id 去重持久化游标，收到 cursor.expired 时快照重置并从最新游标续传；
 * - 有限指数退避重连，卸载仅关闭本地 SSE 连接不影响后台任务。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { consumeTaskEventSse, readEventCursor, writeEventCursor } from '../api/eventStreamReader';
import { dedupSortTaskEvents } from '../api/sseFrameParser';
import { createThrottledBuffer } from '../api/streamThrottle';
import { superagentApi, type SuperAgentEventEnvelope, type TaskDetailResponse } from '../api/superagentApi';
import { AuthExpiredError, getErrorMessage } from '@/shared/api/httpClient';

export type StreamConnectionState = 'idle' | 'connecting' | 'live' | 'reconnecting' | 'closed' | 'error';

const TERMINAL_PHASES = new Set(['completed', 'failed', 'partially_failed', 'cancelled', 'timed_out']);
const SNAPSHOT_PREFIXES = ['task.', 'worker.', 'human.', 'approval.', 'artifact.', 'session.message.'];
const EVENT_PAGE_SIZE = 200;
const RETRY_DELAYS_MS = [1500, 3000, 5000, 8000, 10000];

interface UseTaskEventStreamOptions {
  projectId: number;
  taskId?: number;
  onSnapshot?: (detail: TaskDetailResponse) => void;
  onEvent?: (envelope: SuperAgentEventEnvelope) => void;
  reconnectTrigger?: number;
}

export function useTaskEventStream({
  projectId, taskId, onSnapshot, onEvent, reconnectTrigger = 0,
}: UseTaskEventStreamOptions) {
  const [events, setEvents] = useState<SuperAgentEventEnvelope[]>([]);
  const [cursor, setCursor] = useState(0);
  const [connectionState, setConnectionState] = useState<StreamConnectionState>('idle');
  const [error, setError] = useState('');
  const [hasOlderEvents, setHasOlderEvents] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [manualNonce, setManualNonce] = useState(0);

  const seenIdsRef = useRef<Set<number>>(new Set());
  const cursorRef = useRef(0);
  const oldestIdRef = useRef<number | null>(null);
  const onSnapshotRef = useRef(onSnapshot);
  const onEventRef = useRef(onEvent);
  onSnapshotRef.current = onSnapshot;
  onEventRef.current = onEvent;

  const reconnect = useCallback(() => setManualNonce((n) => n + 1), []);

  const loadOlderEvents = useCallback(async () => {
    const beforeId = oldestIdRef.current;
    if (!projectId || !taskId || !beforeId || loadingOlder || !hasOlderEvents) return;
    setLoadingOlder(true);
    try {
      const older = await superagentApi.listTaskEvents(projectId, taskId, { before_id: beforeId, limit: EVENT_PAGE_SIZE });
      const { fresh } = dedupSortTaskEvents(older, seenIdsRef.current, cursorRef.current);
      if (fresh.length > 0) {
        oldestIdRef.current = fresh[0].id;
        setEvents((prev) => [...fresh, ...prev]);
      }
      setHasOlderEvents(older.length >= EVENT_PAGE_SIZE);
    } catch (cause) {
      setError(getErrorMessage(cause, '加载更早任务事件失败'));
    } finally {
      setLoadingOlder(false);
    }
  }, [hasOlderEvents, loadingOlder, projectId, taskId]);

  useEffect(() => {
    if (!projectId || !taskId) {
      setEvents([]); setCursor(0); setConnectionState('idle'); setError('');
      setHasOlderEvents(false); setLoadingOlder(false);
      seenIdsRef.current = new Set(); cursorRef.current = 0; oldestIdRef.current = null;
      return;
    }

    let disposed = false;
    let retryTimer: number | undefined;
    let syncTimer: number | undefined;
    let activeController: AbortController | null = null;
    let attempt = 0;

    seenIdsRef.current = new Set(); oldestIdRef.current = null;
    const storedCursor = readEventCursor(projectId, taskId);
    cursorRef.current = storedCursor;
    setCursor(storedCursor); setEvents([]); setError(''); setHasOlderEvents(false);

    const incomingBuf = createThrottledBuffer<SuperAgentEventEnvelope[]>([], (batch) => {
      incomingBuf.reset([]);
      if (disposed || batch.length === 0) return;
      for (const item of applyIncoming(batch, false)) {
        onEventRef.current?.(item);
        const key = item.event_type || item.event_family;
        if (SNAPSHOT_PREFIXES.some((p) => key.startsWith(p))) scheduleSnapshot();
      }
    }, 50);

    const applyIncoming = (incoming: SuperAgentEventEnvelope[], replace: boolean) => {
      if (replace) { seenIdsRef.current = new Set(); oldestIdRef.current = null; cursorRef.current = 0; }
      const { fresh, nextCursor } = dedupSortTaskEvents(incoming, seenIdsRef.current, cursorRef.current);
      cursorRef.current = nextCursor;
      if (replace) {
        oldestIdRef.current = fresh[0]?.id ?? null;
        writeEventCursor(projectId, taskId, nextCursor);
        setCursor(nextCursor); setEvents(fresh);
        return fresh;
      }
      if (!fresh.length) return [];
      if (oldestIdRef.current === null || fresh[0].id < oldestIdRef.current) oldestIdRef.current = fresh[0].id;
      writeEventCursor(projectId, taskId, nextCursor);
      setCursor(nextCursor);
      setEvents((prev) => [...prev, ...fresh]);
      return fresh;
    };

    const scheduleSnapshot = () => {
      if (syncTimer) window.clearTimeout(syncTimer);
      syncTimer = window.setTimeout(async () => {
        if (disposed) return;
        try {
          const detail = await superagentApi.getTaskDetail(projectId, taskId);
          if (!disposed) onSnapshotRef.current?.(detail);
        } catch { /* 忽略后台轻量对账瞬时异常 */ }
      }, 260);
    };

    const scheduleRetry = (msg?: string) => {
      if (attempt >= RETRY_DELAYS_MS.length) {
        setConnectionState('error');
        setError(msg || '事件流多次重连失败，请点击重新对账');
        return;
      }
      const delay = RETRY_DELAYS_MS[attempt++];
      if (msg) setError(msg);
      setConnectionState('reconnecting');
      retryTimer = window.setTimeout(() => void runCycle(true, false), delay);
    };

    const runCycle = async (isReconnect: boolean, forceReset: boolean) => {
      if (disposed) return;
      setConnectionState(isReconnect ? 'reconnecting' : 'connecting');
      setError('');

      let snapshot: TaskDetailResponse;
      try {
        snapshot = await superagentApi.getTaskDetail(projectId, taskId);
        if (disposed) return;
        onSnapshotRef.current?.(snapshot);
        if (forceReset || seenIdsRef.current.size === 0) {
          const history = await superagentApi.listTaskEvents(projectId, taskId, { tail: true, limit: EVENT_PAGE_SIZE });
          if (disposed) return;
          applyIncoming(history, forceReset);
          setHasOlderEvents(history.length >= EVENT_PAGE_SIZE);
        }
      } catch (cause) {
        if (!disposed) { setConnectionState('error'); setError(getErrorMessage(cause, '拉取任务快照对账失败')); }
        return;
      }

      if (TERMINAL_PHASES.has(snapshot.task.phase)) { setConnectionState('closed'); return; }

      const controller = new AbortController();
      activeController = controller;
      try {
        const { closedByDone, cursorExpired } = await consumeTaskEventSse(
          projectId, taskId, cursorRef.current,
          {
            onOpen: () => { attempt = 0; setConnectionState('live'); },
            onEvent: (parsed) => { incomingBuf.push((prev) => [...prev, parsed]); },
            onCursorExpired: () => { incomingBuf.reset([]); writeEventCursor(projectId, taskId, 0); cursorRef.current = 0; },
            onDone: () => { incomingBuf.flush(); scheduleSnapshot(); },
            onErrorEvent: (raw) => setError(raw),
          },
          controller.signal,
        );
        if (disposed) return;
        incomingBuf.flush();
        if (cursorExpired) { void runCycle(true, true); return; }
        if (closedByDone) { setConnectionState('closed'); return; }
        scheduleRetry();
      } catch (cause) {
        if (disposed || controller.signal.aborted) return;
        if (cause instanceof AuthExpiredError) { setConnectionState('error'); setError(cause.message); return; }
        scheduleRetry(getErrorMessage(cause, '事件流断开，正在续传'));
      }
    };

    void runCycle(false, false);
    return () => {
      disposed = true;
      incomingBuf.cancel();
      activeController?.abort();
      if (retryTimer) window.clearTimeout(retryTimer);
      if (syncTimer) window.clearTimeout(syncTimer);
    };
  }, [projectId, taskId, reconnectTrigger, manualNonce]);

  return { events, cursor, connectionState, error, hasOlderEvents, loadingOlder, loadOlderEvents, reconnect };
}
