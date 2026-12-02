/**
 * SuperAgent 持久化游标 SSE 实时事件流 Hook：
 * - 携带 Bearer Token 与 Last-Event-ID 订阅任务事件流；
 * - 按 event_id 严格去重并将游标持久化到 sessionStorage；
 * - 刷新或断线重连前先拉取 getTaskDetail 快照对账，再从 after_id 增量续传，确保零重复更新。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { consumeTaskEventSse, readEventCursor, writeEventCursor } from '../api/eventStreamReader';
import {
  superagentApi,
  type SuperAgentEventEnvelope,
  type TaskDetailResponse,
} from '../api/superagentApi';
import { getErrorMessage } from '@/shared/api/httpClient';

export type StreamConnectionState = 'idle' | 'connecting' | 'live' | 'reconnecting' | 'closed' | 'error';

const TERMINAL_PHASES = new Set(['completed', 'failed', 'partially_failed', 'cancelled', 'timed_out']);
const SNAPSHOT_PREFIXES = ['task.', 'worker.', 'human.', 'approval.', 'artifact.', 'session.message.'];

interface UseTaskEventStreamOptions {
  projectId: number;
  taskId?: number;
  onSnapshot?: (detail: TaskDetailResponse) => void;
  onEvent?: (envelope: SuperAgentEventEnvelope) => void;
  reconnectTrigger?: number;
}

export function useTaskEventStream({
  projectId,
  taskId,
  onSnapshot,
  onEvent,
  reconnectTrigger = 0,
}: UseTaskEventStreamOptions) {
  const [events, setEvents] = useState<SuperAgentEventEnvelope[]>([]);
  const [cursor, setCursor] = useState(0);
  const [connectionState, setConnectionState] = useState<StreamConnectionState>('idle');
  const [error, setError] = useState('');
  const [manualNonce, setManualNonce] = useState(0);

  const seenIdsRef = useRef<Set<number>>(new Set());
  const cursorRef = useRef(0);
  const onSnapshotRef = useRef(onSnapshot);
  const onEventRef = useRef(onEvent);
  onSnapshotRef.current = onSnapshot;
  onEventRef.current = onEvent;

  const reconnect = useCallback(() => setManualNonce((n) => n + 1), []);

  useEffect(() => {
    if (!projectId || !taskId) {
      setEvents([]);
      setCursor(0);
      setConnectionState('idle');
      setError('');
      seenIdsRef.current = new Set();
      cursorRef.current = 0;
      return;
    }

    let disposed = false;
    let retryTimer: number | undefined;
    let syncTimer: number | undefined;
    let activeController: AbortController | null = null;
    let attempt = 0;

    seenIdsRef.current = new Set();
    const initialCursor = readEventCursor(projectId, taskId);
    cursorRef.current = initialCursor;
    setCursor(initialCursor);
    setEvents([]);
    setError('');

    const appendUnique = (incoming: SuperAgentEventEnvelope[]) => {
      const fresh: SuperAgentEventEnvelope[] = [];
      for (const ev of incoming) {
        const eid = Number(ev.event_id ?? ev.id ?? 0);
        if (!eid || seenIdsRef.current.has(eid)) continue;
        seenIdsRef.current.add(eid);
        fresh.push({ ...ev, event_id: eid, id: eid });
        if (eid > cursorRef.current) cursorRef.current = eid;
      }
      if (!fresh.length) return [];
      writeEventCursor(projectId, taskId, cursorRef.current);
      setCursor(cursorRef.current);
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
        } catch {
          // 忽略后台轻量对账瞬时异常
        }
      }, 260);
    };

    const runCycle = async (isReconnect: boolean) => {
      if (disposed) return;
      setConnectionState(isReconnect ? 'reconnecting' : 'connecting');
      setError('');

      let snapshot: TaskDetailResponse;
      try {
        snapshot = await superagentApi.getTaskDetail(projectId, taskId);
        if (disposed) return;
        onSnapshotRef.current?.(snapshot);
        if (seenIdsRef.current.size === 0) {
          const history = await superagentApi.listTaskEvents(projectId, taskId, { after_id: 0, limit: 300 });
          if (disposed) return;
          appendUnique(history);
        }
      } catch (cause) {
        if (!disposed) {
          setConnectionState('error');
          setError(getErrorMessage(cause, '拉取任务快照对账失败'));
        }
        return;
      }

      if (TERMINAL_PHASES.has(snapshot.task.phase)) {
        setConnectionState('closed');
        return;
      }

      const controller = new AbortController();
      activeController = controller;
      try {
        const closedByDone = await consumeTaskEventSse(
          projectId,
          taskId,
          cursorRef.current,
          {
            onOpen: () => {
              attempt = 0;
              setConnectionState('live');
            },
            onEvent: (parsed) => {
              for (const item of appendUnique([parsed])) {
                onEventRef.current?.(item);
                if (SNAPSHOT_PREFIXES.some((p) => item.event_family.startsWith(p))) {
                  scheduleSnapshot();
                }
              }
            },
            onDone: () => scheduleSnapshot(),
            onErrorEvent: (raw) => setError(raw),
          },
          controller.signal,
        );
        if (disposed) return;
        if (closedByDone) {
          setConnectionState('closed');
          return;
        }
        attempt += 1;
        setConnectionState('reconnecting');
        retryTimer = window.setTimeout(() => void runCycle(true), Math.min(5000, 1500 * attempt));
      } catch (cause) {
        if (disposed || controller.signal.aborted) return;
        attempt += 1;
        setError(getErrorMessage(cause, '事件流断开，正在续传'));
        setConnectionState('reconnecting');
        retryTimer = window.setTimeout(() => void runCycle(true), Math.min(5000, 1500 * attempt));
      }
    };

    void runCycle(false);
    return () => {
      disposed = true;
      activeController?.abort();
      if (retryTimer) window.clearTimeout(retryTimer);
      if (syncTimer) window.clearTimeout(syncTimer);
    };
  }, [projectId, taskId, reconnectTrigger, manualNonce]);

  return { events, cursor, connectionState, error, reconnect };
}
