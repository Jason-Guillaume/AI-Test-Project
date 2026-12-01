import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { agentWorkbenchApi } from '../api/agentWorkbenchApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';

export interface ToolEvent {
  id: string;
  name: string;
  completed: boolean;
  args?: unknown;
}

export function useAgentStream(projectId: number) {
  const [draft, setDraft] = useState('');
  const [events, setEvents] = useState<ToolEvent[]>([]);
  const [traceId, setTraceId] = useState('');
  const [error, setError] = useState('');
  const [running, setRunning] = useState(false);
  const controller = useRef<AbortController>();
  const client = useQueryClient();
  useEffect(() => () => controller.current?.abort(), []);

  async function refresh(sessionId: number) {
    await Promise.all([
      client.invalidateQueries({ queryKey: queryKeys.agentWorkbench.messages(projectId, sessionId) }),
      client.invalidateQueries({ queryKey: queryKeys.agentWorkbench.approvals(projectId) }),
      client.invalidateQueries({ queryKey: queryKeys.agentWorkbench.sessions(projectId) }),
    ]);
  }

  async function send(sessionId: number, prompt: string, skills: string[], modelId?: number) {
    if (controller.current) return false;
    const run = new AbortController();
    controller.current = run;
    setRunning(true);
    setDraft('');
    setEvents([]);
    setTraceId('');
    setError('');
    let finished = false;

    try {
      await agentWorkbenchApi.streamTurn(projectId, sessionId, {
        message: prompt, load_skill_slugs: skills, model_id: modelId,
      }, ({ event, data }) => {
        if (event === 'done') {
          finished = true;
          return;
        }
        if (!['delta', 'error', 'meta', 'tool_call', 'tool_result'].includes(event)) return;
        const packet = JSON.parse(data) as Record<string, unknown>;
        if (event === 'error') throw new Error(String(packet.message ?? '生成失败'));
        if (event === 'delta' && typeof packet.text === 'string') {
          setDraft((current) => current + packet.text);
        }
        if (event === 'meta' && typeof packet.trace_id === 'string') setTraceId(packet.trace_id);
        if ((event === 'tool_call' || event === 'tool_result') && typeof packet.tool_call_id === 'string') {
          const id = packet.tool_call_id;
          setEvents((current) => {
            const previous = current.find((item) => item.id === id);
            const next = {
              id, name: String(packet.tool || previous?.name || '工具调用'),
              completed: event === 'tool_result', args: packet.args ?? previous?.args,
            };
            return previous ? current.map((item) => item.id === id ? next : item) : [...current, next];
          });
        }
      }, run.signal);
      if (!finished && !run.signal.aborted) throw new Error('连接在生成完成前断开');
      return finished;
    } catch (cause) {
      if (!run.signal.aborted) setError(getErrorMessage(cause, '对话中断'));
      return false;
    } finally {
      await refresh(sessionId);
      controller.current = undefined;
      setRunning(false);
    }
  }

  async function stop(sessionId: number) {
    try {
      await agentWorkbenchApi.cancelSession(projectId, sessionId);
      controller.current?.abort();
    } catch (cause) {
      setError(getErrorMessage(cause, '停止生成失败'));
    }
  }

  return { draft, events, traceId, error, running, send, stop };
}
