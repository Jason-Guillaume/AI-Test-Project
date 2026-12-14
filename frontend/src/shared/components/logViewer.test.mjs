import assert from 'node:assert/strict';
import test from 'node:test';
import {
  appendLogChunk,
  createIncrementalLogBuffer,
  resolveLogLevel,
} from './logBuffer.ts';

test('增量切分支持跨块残片与多字节 UTF-8 文本拼接', () => {
  let buf = createIncrementalLogBuffer();
  buf = appendLogChunk(buf, '第一行中文😀\r\n第二行前');
  assert.deepEqual(buf.lines.map((l) => l.message), ['第一行中文😀']);
  assert.equal(buf.pendingTail, '第二行前');

  buf = appendLogChunk(buf, '半部分结束\n第三行无换行');
  assert.deepEqual(buf.lines.map((l) => l.message), ['第一行中文😀', '第二行前半部分结束']);
  assert.equal(buf.pendingTail, '第三行无换行');
});

test('有界缓存强制执行最大行数（10,000 行）淘汰最旧日志', () => {
  let buf = createIncrementalLogBuffer();
  const batch = Array.from({ length: 120 }, (_, i) => `line-${i}`).join('\n') + '\n';
  buf = appendLogChunk(buf, batch, 50, 2_000_000);
  assert.equal(buf.lines.length, 50);
  assert.equal(buf.lines[0].message, 'line-70');
  assert.equal(buf.lines[49].message, 'line-119');
});

test('有界缓存强制执行最大字符数（2MB）与未换行尾部截断', () => {
  let buf = createIncrementalLogBuffer();
  const payload = Array.from({ length: 30 }, (_, i) => `row-${String(i).padStart(2, '0')}-${'x'.repeat(20)}`).join('\n') + '\n';
  buf = appendLogChunk(buf, payload, 10_000, 200);
  const totalChars = buf.lines.reduce((acc, item) => acc + item.message.length, 0) + buf.pendingTail.length;
  assert.ok(totalChars <= 200);
  assert.equal(buf.lines.at(-1)?.message.startsWith('row-29-'), true);

  const tailBuf = appendLogChunk(createIncrementalLogBuffer(), 'z'.repeat(1000), 10_000, 128);
  assert.equal(tailBuf.pendingTail.length, 128);
});

test('pytest 报错模式自动识别为 ERROR 级别', () => {
  assert.equal(resolveLogLevel({ message: 'FAILED tests/test_demo.py::test_a' }), 'ERROR');
  assert.equal(resolveLogLevel({ message: 'AssertionError: expected 1 == 2' }), 'ERROR');
  assert.equal(resolveLogLevel({ message: '普通运行输出' }), 'INFO');
  assert.equal(resolveLogLevel({ message: '自定义警告', level: 'WARN' }), 'WARN');
});
