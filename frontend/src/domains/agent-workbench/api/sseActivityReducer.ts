/**
 * SuperAgent 实时草稿对账器（delta/cumulative/snapshot/fallback/non-streaming）与活动时间线归约器。
 * 保持纯函数无副作用，供对话流、任务事件流与单元测试直接复用。
 */
import type { SuperAgentEventEnvelope } from './superagentTypes';

export interface StreamDraftState {
  text: string;
  activeAttemptId: string | null;
  nonStreamingNotice: string | null;
  fallbackNotice: string | null;
}

export const INITIAL_STREAM_DRAFT_STATE: StreamDraftState = {
  text: '',
  activeAttemptId: null,
  nonStreamingNotice: null,
  fallbackNotice: null,
};

export type ActivityKind = 'context' | 'rag' | 'skill' | 'model' | 'tool' | 'delegation' | 'human';
export type ActivityStatus = 'pending' | 'success' | 'error';

export interface LiveActivityItem {
  key: string;
  kind: ActivityKind;
  status: ActivityStatus;
  title: string;
  description?: string;
  badge?: string;
  durationMs?: number;
  callId?: string;
  detail?: Record<string, unknown>;
  timestamp?: string | null;
}

function str(val: unknown, fallback = ''): string {
  return typeof val === 'string' && val.trim() ? val.trim() : fallback;
}

function num(val: unknown): number | undefined {
  return typeof val === 'number' && Number.isFinite(val) ? val : undefined;
}

/** 对账 delta / cumulative / snapshot / model.fallback.triggered / session.non_streaming 草稿状态。 */
export function reconcileStreamDraft(
  state: StreamDraftState,
  eventType: string,
  payload: Record<string, unknown>,
  attemptId?: string | null,
): StreamDraftState {
  if (eventType === 'model.attempt.started') {
    const nextAttempt = attemptId ?? str(payload.attempt_id) ?? state.activeAttemptId;
    const streamingSupported = payload.streaming_supported;
    const notice = streamingSupported === false ? '模型不支持流式输出，正在等待完整响应…' : state.nonStreamingNotice;
    return { ...state, activeAttemptId: nextAttempt || state.activeAttemptId, nonStreamingNotice: notice };
  }
  if (eventType === 'session.non_streaming') {
    const modelId = str(payload.model_id);
    const notice = modelId ? `模型（${modelId}）不支持流式输出，正在等待完整响应…` : '模型不支持流式输出，正在等待完整响应…';
    return { ...state, nonStreamingNotice: notice };
  }
  if (eventType === 'model.fallback.triggered') {
    const prevId = str(payload.previous_attempt_id);
    const nextId = str(payload.new_attempt_id) || attemptId || null;
    const fromModel = str(payload.from_model_id, '主模型');
    const toModel = str(payload.to_model_id, '备用模型');
    const shouldReset = payload.reset_partial_output === true || (Boolean(prevId) && prevId === state.activeAttemptId);
    return {
      text: shouldReset ? '' : state.text,
      activeAttemptId: nextId,
      nonStreamingNotice: null,
      fallbackNotice: `已从 ${fromModel} 自动切换至 ${toModel}，正在重新生成回复…`,
    };
  }
  if (eventType === 'session.message.delta' || eventType === 'token' || eventType === 'delta') {
    const incomingAttempt = attemptId ?? (str(payload.attempt_id) || null);
    const switchedAttempt = Boolean(incomingAttempt && state.activeAttemptId && incomingAttempt !== state.activeAttemptId);
    const baseText = switchedAttempt ? '' : state.text;
    const mode = str(payload.delivery_mode);
    if (mode === 'delta') {
      const deltaText = typeof payload.delta_text === 'string' ? payload.delta_text : '';
      return {
        ...state,
        text: baseText + deltaText,
        activeAttemptId: incomingAttempt ?? state.activeAttemptId,
        nonStreamingNotice: null,
      };
    }
    const full = typeof payload.cumulative_text === 'string'
      ? payload.cumulative_text
      : typeof payload.reply === 'string'
        ? payload.reply
        : typeof payload.text === 'string'
          ? payload.text
          : baseText;
    return {
      ...state,
      text: full,
      activeAttemptId: incomingAttempt ?? state.activeAttemptId,
      nonStreamingNotice: null,
    };
  }
  if (eventType === 'cursor.expired') return { ...INITIAL_STREAM_DRAFT_STATE };
  if (eventType === 'turn.snapshot') {
    const snapReply = typeof payload.reply === 'string' ? payload.reply : '';
    return { ...state, text: payload.reset === true ? snapReply : (snapReply || state.text), nonStreamingNotice: null };
  }
  if (eventType === 'session.message.completed') {
    const full = typeof payload.cumulative_text === 'string' ? payload.cumulative_text : state.text;
    return { ...state, text: full, nonStreamingNotice: null };
  }
  return state;
}

function upsertActivity(items: LiveActivityItem[], next: LiveActivityItem): LiveActivityItem[] {
  const idx = items.findIndex((item) => item.key === next.key);
  if (idx < 0) return [...items, next];
  const prev = items[idx];
  const mergedDetail = prev.detail || next.detail ? { ...(prev.detail ?? {}), ...(next.detail ?? {}) } : undefined;
  const updated = [...items];
  updated[idx] = { ...prev, ...next, detail: mergedDetail };
  return updated;
}

function reduceContextAndSkillEvent(
  items: LiveActivityItem[],
  type: string,
  p: Record<string, unknown>,
  ts: string | null,
): LiveActivityItem[] | null {
  if (type === 'context.resolving') {
    const count = num(p.requested_ref_count) ?? 0;
    return upsertActivity(items, {
      key: 'context:scope', kind: 'context', status: 'pending', title: '解析项目授权上下文',
      description: p.has_directory_scope ? '正在展开目录作用域并二次鉴权…' : `正在校验 ${count} 项引用…`, timestamp: ts,
    });
  }
  if (type === 'context.resolved') {
    const parts = [`已授权 ${num(p.resolved_count) ?? 0} 项`];
    if ((num(p.omitted_count) ?? 0) > 0) parts.push(`省略 ${num(p.omitted_count)} 项`);
    if ((num(p.rejected_count) ?? 0) > 0) parts.push(`拦截 ${num(p.rejected_count)} 项`);
    if ((num(p.stale_count) ?? 0) > 0) parts.push(`版本更新 ${num(p.stale_count)} 项`);
    return upsertActivity(items, {
      key: 'context:scope', kind: 'context', status: 'success', title: '项目上下文已就绪',
      description: parts.join(' · '), badge: str(p.knowledge_retrieval, 'auto'), detail: p, timestamp: ts,
    });
  }
  if (type === 'rag.retrieval.started') {
    const q = str(p.query_preview);
    return upsertActivity(items, {
      key: 'rag:retrieval', kind: 'rag', status: 'pending', title: '检索项目知识库',
      description: q ? `查询：${q.slice(0, 60)}` : '正在执行混合检索与重排…', timestamp: ts,
    });
  }
  if (type === 'rag.retrieval.completed') {
    const model = str(p.embedding_model);
    return upsertActivity(items, {
      key: 'rag:retrieval', kind: 'rag', status: 'success', title: '知识检索完成',
      description: `命中 ${num(p.assembled_hit_count) ?? 0}/${num(p.raw_hit_count) ?? 0} 段${model ? ` · ${model}` : ''}`,
      badge: str(p.retrieval_mode, 'hybrid'), detail: p, timestamp: ts,
    });
  }
  if (type === 'rag.retrieval.degraded') {
    return upsertActivity(items, {
      key: 'rag:retrieval', kind: 'rag', status: 'error', title: '知识检索已降级',
      description: str(p.degraded_reason, '向量检索或重排不可用，已自动回退'),
      badge: str(p.retrieval_mode, 'degraded'), detail: p, timestamp: ts,
    });
  }
  if (type === 'skill.loaded' || type === 'skill.budget.trimmed') {
    const slug = str(p.slug, 'skill');
    const ver = str(p.version);
    const trimmed = type === 'skill.budget.trimmed' || p.truncated === true;
    return upsertActivity(items, {
      key: `skill:${slug}`, kind: 'skill', status: 'success',
      title: `加载技能 ${slug}${ver ? ` v${ver}` : ''}`,
      description: trimmed
        ? `受预算约束已裁剪（分配 ${num(p.allocated_tokens) ?? 0} / 请求 ${num(p.requested_tokens) ?? 0} tok）`
        : `消耗 ${num(p.token_cost) ?? num(p.allocated_tokens) ?? 0} tok · 剩余预算 ${num(p.budget_remaining) ?? 0} tok`,
      badge: trimmed ? '已裁剪' : str(p.source, 'on_demand'), detail: p, timestamp: ts,
    });
  }
  return null;
}

function reduceToolAndDelegationEvent(
  items: LiveActivityItem[],
  ev: SuperAgentEventEnvelope,
  type: string,
  p: Record<string, unknown>,
  ts: string | null,
): LiveActivityItem[] | null {
  if (type === 'tool.started' || type === 'tool.completed' || type === 'tool.failed' || type === 'tool.timeout') {
    const callId = str(p.call_id, String(ev.event_id));
    const durationMs = num(p.duration_ms);
    const status: ActivityStatus = type === 'tool.started' ? 'pending' : type === 'tool.completed' ? 'success' : 'error';
    const desc = type === 'tool.started' ? '正在执行工具调用…'
      : type === 'tool.completed' ? `执行成功${durationMs !== undefined ? ` · ${durationMs}ms` : ''}`
      : type === 'tool.timeout' ? `执行超时（${num(p.timeout_seconds) ?? 0}s）`
      : str(p.error_message, str(p.error_code, '工具调用失败'));
    return upsertActivity(items, {
      key: `tool:${callId}`, kind: 'tool', status, callId, durationMs,
      title: `工具 · ${str(p.tool_name, 'tool')}`, description: desc,
      badge: str(p.tool_source, 'platform') === 'mcp' ? 'MCP' : '平台工具', detail: p, timestamp: ts,
    });
  }
  if (type === 'model.fallback.triggered') {
    return upsertActivity(items, {
      key: `fallback:${str(p.new_attempt_id, String(ev.event_id))}`, kind: 'model', status: 'error',
      title: '模型触发降级切换',
      description: `${str(p.from_model_id, '主模型')} → ${str(p.to_model_id, '备用模型')}（${str(p.reason_message, str(p.reason_code, '重试'))}）`,
      badge: '重置草稿', detail: p, timestamp: ts,
    });
  }
  if (type.startsWith('worker.')) {
    const labels: Record<string, string> = {
      queued: '排队中', planning: '规划中', running: '执行中', waiting_approval: '等待审批', paused: '已暂停',
      retrying: '重试中', completed: '已完成', failed: '失败', cancelled: '已取消', progress: '执行中',
    };
    const phase = str(p.phase, type.slice(7));
    const wid = ev.worker_id ?? ev.worker_run_id ?? num(p.worker_run_id) ?? ev.event_id;
    const status: ActivityStatus = phase === 'completed' ? 'success'
      : phase === 'failed' || phase === 'cancelled' ? 'error' : 'pending';
    return upsertActivity(items, {
      key: `worker:${wid}`, kind: 'delegation', status,
      title: `协作节点 · ${str(p.title, str(p.node_key, `Worker #${wid}`))}`,
      description: p.indeterminate === true ? '执行中（总步数未知）' : str(p.message, str(p.status_reason, type)),
      badge: labels[phase] ?? phase, detail: p, timestamp: ts,
    });
  }
  if (type === 'task.created') {
    const tid = ev.task_id ?? num(p.task_id) ?? ev.event_id;
    return upsertActivity(items, {
      key: `task:${tid}`, kind: 'delegation', status: 'success', title: `任务委派 · #${tid}`,
      description: str(p.title, str(p.task_phase, '已创建多 Agent 协作任务')), badge: '任务委派', detail: p, timestamp: ts,
    });
  }
  if (type === 'turn.cancelled') return items.map((item) => (item.status === 'pending' ? { ...item, status: 'error', description: '已由用户主动停止' } : item));
  if (type === 'approval.required' || type === 'human.input.required') {
    return upsertActivity(items, {
      key: `human:${String(ev.event_id)}`, kind: 'human', status: 'pending',
      title: type === 'approval.required' ? '等待高风险操作审批' : '等待人工补充信息',
      description: str(p.title, str(p.prompt, '请在工作台或待处理事项中确认')),
      badge: '待处理', detail: p, timestamp: ts,
    });
  }
  return null;
}

/** 将统一事件信封归约为实时活动时间线列表（供 @ant-design/x ThoughtChain 渲染）。 */
export function reduceLiveActivity(
  items: LiveActivityItem[],
  envelope: SuperAgentEventEnvelope,
): LiveActivityItem[] {
  const type = envelope.event_type || envelope.event_family;
  const payload = envelope.payload ?? {};
  const ts = envelope.timestamp ?? null;

  const ctxNext = reduceContextAndSkillEvent(items, type, payload, ts);
  if (ctxNext) return ctxNext;
  const toolNext = reduceToolAndDelegationEvent(items, envelope, type, payload, ts);
  if (toolNext) return toolNext;

  if (type === 'model.attempt.started') {
    const attemptKey = envelope.attempt_id ?? str(payload.attempt_id, 'att-1');
    const modelId = str(payload.model_id, '默认模型');
    const nonStream = payload.streaming_supported === false;
    return upsertActivity(items, {
      key: `model:${attemptKey}`,
      kind: 'model',
      status: 'pending',
      title: `模型推理 · ${modelId}`,
      description: nonStream ? '当前模型不支持流式输出，正在等待完整响应…' : '实时流式生成中…',
      badge: nonStream ? '非流式' : str(payload.provider, '流式'),
      detail: payload,
      timestamp: ts,
    });
  }
  if (type === 'session.message.completed' || type === 'stream.done') {
    return items.map((item) => (item.kind === 'model' && item.status === 'pending' ? { ...item, status: 'success', description: '响应已完成' } : item));
  }
  return items;
}

/** 带持久化 event_id 去重的活动归约，避免断线重连回放与实时推送产生重复活动项。 */
export function reduceLiveActivityDedup(
  items: LiveActivityItem[],
  envelope: SuperAgentEventEnvelope,
  seenEventIds: Set<string>,
): LiveActivityItem[] {
  const isEphemeral = envelope.persisted === false || envelope.event_type === 'session.message.delta';
  const key = !isEphemeral && envelope.event_id ? String(envelope.event_id) : '';
  if (key && seenEventIds.has(key)) return items;
  if (key) seenEventIds.add(key);
  return reduceLiveActivity(items, envelope);
}
