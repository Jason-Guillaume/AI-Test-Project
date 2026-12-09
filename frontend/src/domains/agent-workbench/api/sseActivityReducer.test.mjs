import assert from 'node:assert/strict';
import test from 'node:test';
import {
  INITIAL_STREAM_DRAFT_STATE,
  reconcileStreamDraft,
  reduceLiveActivity,
  reduceLiveActivityDedup,
} from './sseActivityReducer.ts';
import { dedupSortTaskEvents, extractNumericCursor, parseSseStream } from './sseFrameParser.ts';

function streamFromChunks(chunks) {
  const encoder = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
}

test('parseSseStream 正确解析 id/event/data 并跳过心跳注释帧', async () => {
  const body = streamFromChunks([
    ': heartbeat\n\nid: 41\nevent: session.message.delta\ndata: {"delivery_mode":"delta","delta_text":"你好"}\n\n',
    'id: 42\nevent: done\ndata: {"phase":"completed"}\n\n',
  ]);
  const frames = [];
  for await (const frame of parseSseStream(body, new AbortController().signal)) {
    frames.push(frame);
  }
  assert.equal(frames.length, 2);
  assert.equal(frames[0].id, '41');
  assert.equal(frames[0].name, 'session.message.delta');
  assert.equal(frames[1].id, '42');
  assert.equal(frames[1].name, 'done');
});

test('reconcileStreamDraft 正确处理增量 delta、cumulative 替换、fallback 重置与非流式提示', () => {
  let state = INITIAL_STREAM_DRAFT_STATE;
  state = reconcileStreamDraft(state, 'model.attempt.started', { model_id: 'primary', streaming_supported: true }, 'att-1');
  state = reconcileStreamDraft(state, 'session.message.delta', { delivery_mode: 'delta', delta_text: '主模型半截' }, 'att-1');
  state = reconcileStreamDraft(state, 'session.message.delta', { delivery_mode: 'delta', delta_text: '草稿' }, 'att-1');
  assert.equal(state.text, '主模型半截草稿');

  // 触发模型降级且 reset_partial_output=true：必须清空未提交旧草稿
  state = reconcileStreamDraft(
    state,
    'model.fallback.triggered',
    {
      previous_attempt_id: 'att-1',
      new_attempt_id: 'att-2',
      from_model_id: 'primary',
      to_model_id: 'backup',
      reset_partial_output: true,
    },
    'att-2',
  );
  assert.equal(state.text, '');
  assert.equal(state.activeAttemptId, 'att-2');
  assert.ok(state.fallbackNotice?.includes('backup'));

  state = reconcileStreamDraft(state, 'session.message.delta', { delivery_mode: 'delta', delta_text: '新模型回复' }, 'att-2');
  assert.equal(state.text, '新模型回复');

  // cumulative / snapshot 全量替换
  state = reconcileStreamDraft(state, 'session.message.delta', { delivery_mode: 'cumulative', cumulative_text: '权威完整文本' }, 'att-2');
  assert.equal(state.text, '权威完整文本');

  // 非流式模型显式状态
  state = reconcileStreamDraft(state, 'session.non_streaming', { model_id: 'o1-mini', reason: 'model_capability_disabled' }, 'att-3');
  assert.ok(state.nonStreamingNotice?.includes('不支持流式输出'));
});

test('reduceLiveActivity 按 call_id 合并工具起止并归约上下文、RAG、Skill 与 Worker 事件', () => {
  const base = {
    event_id: 1,
    id: 1,
    project_id: 10,
    task_id: 2,
    session_id: 3,
    worker_run_id: null,
    job_id: null,
    trace_id: '',
    timestamp: '2026-12-08T08:00:00Z',
  };

  let items = [];
  items = reduceLiveActivity(items, {
    ...base,
    event_type: 'context.resolved',
    event_family: 'context',
    payload: { resolved_count: 5, omitted_count: 1, rejected_count: 0, stale_count: 0, knowledge_retrieval: 'auto' },
  });
  items = reduceLiveActivity(items, {
    ...base,
    event_id: 2,
    id: 2,
    event_type: 'rag.retrieval.completed',
    event_family: 'context',
    payload: { retrieval_mode: 'hybrid', embedding_model: 'bge-m3', raw_hit_count: 8, assembled_hit_count: 3 },
  });
  items = reduceLiveActivity(items, {
    ...base,
    event_id: 3,
    id: 3,
    event_type: 'skill.budget.trimmed',
    event_family: 'context',
    payload: { slug: 'api-contract', version: '1.2', requested_tokens: 1800, allocated_tokens: 900, truncated: true },
  });
  items = reduceLiveActivity(items, {
    ...base,
    event_id: 4,
    id: 4,
    event_type: 'tool.started',
    event_family: 'tool',
    payload: { call_id: 'call-99', tool_name: 'query_apis', tool_source: 'platform', args_summary: { keyword: 'order' } },
  });
  assert.equal(items.find((x) => x.key === 'tool:call-99')?.status, 'pending');

  items = reduceLiveActivity(items, {
    ...base,
    event_id: 5,
    id: 5,
    event_type: 'tool.completed',
    event_family: 'tool',
    payload: { call_id: 'call-99', tool_name: 'query_apis', tool_source: 'platform', duration_ms: 42, result_summary: { total: 3 } },
  });

  const toolItem = items.find((x) => x.key === 'tool:call-99');
  assert.equal(toolItem?.status, 'success');
  assert.equal(toolItem?.durationMs, 42);
  assert.deepEqual(toolItem?.detail?.args_summary, { keyword: 'order' });
  assert.deepEqual(toolItem?.detail?.result_summary, { total: 3 });
  assert.equal(items.find((x) => x.key === 'context:scope')?.status, 'success');
  assert.equal(items.find((x) => x.key === 'rag:retrieval')?.status, 'success');
  assert.equal(items.find((x) => x.key === 'skill:api-contract')?.badge, '已裁剪');
});

test('dedupSortTaskEvents 与 extractNumericCursor 严格按单调游标去重升序排列', () => {
  assert.equal(extractNumericCursor({ event_id: 'evt_128' }), 128);
  const seen = new Set([10]);
  const base = {
    event_type: 'worker.progress',
    event_family: 'delegation',
    project_id: 1,
    task_id: 1,
    session_id: null,
    worker_run_id: 1,
    job_id: null,
    trace_id: '',
    timestamp: null,
    payload: {},
  };
  const { fresh, nextCursor } = dedupSortTaskEvents(
    [
      { ...base, event_id: 12, id: 12, sequence: 12 },
      { ...base, event_id: 10, id: 10, sequence: 10 },
      { ...base, event_id: 11, id: 11, sequence: 11 },
    ],
    seen,
    10,
  );
  assert.deepEqual(fresh.map((e) => e.id), [11, 12]);
  assert.equal(nextCursor, 12);
});

test('reconcileStreamDraft 与 reduceLiveActivityDedup 正确处理 turn.snapshot、cursor.expired、task.created 与事件去重', () => {
  let state = INITIAL_STREAM_DRAFT_STATE;
  state = reconcileStreamDraft(state, 'turn.snapshot', { reply: '恢复的半截内容', reset: true });
  assert.equal(state.text, '恢复的半截内容');

  state = reconcileStreamDraft(state, 'cursor.expired', { requested_after_id: 1, latest_event_id: 20 });
  assert.equal(state.text, '');

  const seen = new Set();
  const base = {
    project_id: 1, task_id: 9, session_id: 2, worker_run_id: null, job_id: null, trace_id: '', timestamp: null,
  };
  let items = [];
  const toolEv = {
    ...base, event_id: 'evt_50', id: 50, event_type: 'tool.started', event_family: 'tool',
    payload: { call_id: 'c-1', tool_name: 'mcp_search', tool_source: 'mcp' },
  };
  items = reduceLiveActivityDedup(items, toolEv, seen);
  items = reduceLiveActivityDedup(items, toolEv, seen); // 重连重复推送应去重
  assert.equal(items.length, 1);
  assert.equal(items[0].badge, 'MCP');

  items = reduceLiveActivityDedup(items, {
    ...base, event_id: 'evt_51', id: 51, event_type: 'task.created', event_family: 'delegation',
    payload: { task_id: 9, title: '接口覆盖分析' },
  }, seen);
  assert.equal(items.some((x) => x.key === 'task:9' && x.badge === '任务委派'), true);
});
