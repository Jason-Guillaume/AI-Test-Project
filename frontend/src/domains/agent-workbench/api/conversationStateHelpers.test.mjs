import assert from 'node:assert/strict';
import test from 'node:test';
import {
  createRequestToken,
  isCurrentRequestToken,
  isNotFoundOrForbiddenError,
  mergeMessagesById,
  readStoredDraft,
  writeStoredDraft,
} from './conversationStateHelpers.ts';

test('按消息 ID 稳定归并历史页与新增实时消息（无重复、无覆盖）', () => {
  const latest = [
    { id: 201, role: 'user', content: '最新问题', created_at: null },
    { id: 202, role: 'assistant', content: '最新回答', created_at: null },
  ];
  const earlier = [
    { id: 151, role: 'user', content: '更早问题', created_at: null },
    { id: 201, role: 'user', content: '最新问题', created_at: null },
  ];
  const merged = mergeMessagesById(earlier, latest);
  assert.deepEqual(merged.map((m) => m.id), [151, 201, 202]);

  const withStreamed = mergeMessagesById(merged, [
    { id: 203, role: 'user', content: '并发新消息', created_at: null },
  ]);
  assert.deepEqual(withStreamed.map((m) => m.id), [151, 201, 202, 203]);
});

test('请求归属令牌隔离 A->B 会话切换与迟到回调', () => {
  let active = createRequestToken(1, 101);
  const tokenA = active;
  assert.equal(isCurrentRequestToken(active, tokenA), true);

  // 切换至会话 B：中止 A 并发起 B 的新请求
  tokenA.controller.abort();
  active = createRequestToken(1, 202);
  const tokenB = active;

  // A 迟到回调或 finally 到达时不再拥有状态修改权，B 保持有效
  assert.equal(isCurrentRequestToken(active, tokenA), false);
  assert.equal(isCurrentRequestToken(active, tokenB), true);
});

test('严格区分 403/404 与瞬时网络/5xx 故障', () => {
  assert.equal(isNotFoundOrForbiddenError({ response: { status: 404 } }), true);
  assert.equal(isNotFoundOrForbiddenError({ response: { status: 403 } }), true);
  assert.equal(isNotFoundOrForbiddenError({ status: 404 }), true);
  assert.equal(isNotFoundOrForbiddenError({ response: { status: 502 } }), false);
  assert.equal(isNotFoundOrForbiddenError({ response: { status: 500 } }), false);
  assert.equal(isNotFoundOrForbiddenError(new Error('Network Error')), false);
});

test('按项目、作用域与会话隔离可恢复草稿', () => {
  const store = new Map();
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: (k) => { store.delete(k); },
  };
  writeStoredDraft(1, 'home', 10, '会话10草稿');
  writeStoredDraft(1, 'home', 20, '会话20草稿');
  writeStoredDraft(2, 'home', 10, '项目2草稿');
  assert.equal(readStoredDraft(1, 'home', 10), '会话10草稿');
  assert.equal(readStoredDraft(1, 'home', 20), '会话20草稿');
  assert.equal(readStoredDraft(2, 'home', 10), '项目2草稿');
  writeStoredDraft(1, 'home', 10, '');
  assert.equal(readStoredDraft(1, 'home', 10), '');
});
