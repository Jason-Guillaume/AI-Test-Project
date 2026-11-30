// 公开缺陷批次分享纯函数与安全边界单元测试。
import assert from 'node:assert/strict';
import { readdir, readFile } from 'node:fs/promises';
import test from 'node:test';
import ts from 'typescript';

const batchStateSource = await readFile(
  new URL('../src/pages/public/DefectShare/batchState.ts', import.meta.url),
  'utf8',
);
const transpiled = ts.transpileModule(batchStateSource, {
  compilerOptions: { module: ts.ModuleKind.ES2022 },
}).outputText;
const {
  BATCH_PAGE_SIZE,
  attachmentTypeLabel,
  extractSeverityOptions,
  filterBatchItems,
  formatFileSize,
  getAdjacentShareIds,
  isPreviewableContentType,
  isRepairDraftDirty,
  pageForShareId,
  paginateBatchItems,
  summarizeBlockText,
} = await import(`data:text/javascript;base64,${Buffer.from(transpiled).toString('base64')}`);

const sampleItems = Array.from({ length: 25 }, (_, index) => {
  const num = index + 1;
  return {
    share_id: `share-${num}`,
    bug_no: `BUG-${1000 + num}`,
    title: num % 2 === 0 ? `支付接口超时异常 ${num}` : `订单详情刷新延迟 ${num}`,
    severity_label: num % 3 === 0 ? '致命' : num % 3 === 1 ? '严重' : '一般',
    status: num % 2 === 0 ? '处理中' : '待确认',
  };
});

test('关键词与严重程度组合筛选保持原批次顺序且忽略大小写', () => {
  const byNo = filterBatchItems(sampleItems, ' bug-1024 ', '');
  assert.deepEqual(byNo.map((item) => item.share_id), ['share-24']);

  const combined = filterBatchItems(sampleItems, '支付接口', '致命');
  assert.deepEqual(
    combined.map((item) => item.share_id),
    ['share-6', 'share-12', 'share-18', 'share-24'],
  );

  const withNullTitle = filterBatchItems(
    [{ share_id: 's1', bug_no: 'BUG-1', title: null, severity_label: null, status: null }],
    'bug-1',
    '',
  );
  assert.equal(withNullTitle.length, 1);
});

test('严重程度选项按严重度排序去重，自定义标签跟在后面', () => {
  const options = extractSeverityOptions([
    { share_id: '1', bug_no: 'B1', title: 'a', severity_label: '一般', status: null },
    { share_id: '2', bug_no: 'B2', title: 'b', severity_label: '自定义级', status: null },
    { share_id: '3', bug_no: 'B3', title: 'c', severity_label: '致命', status: null },
    { share_id: '4', bug_no: 'B4', title: 'd', severity_label: '严重', status: null },
    { share_id: '5', bug_no: 'B5', title: 'e', severity_label: '致命', status: null },
  ]);
  assert.deepEqual(options, ['致命', '严重', '一般', '自定义级']);
});

test('本地分页默认每页 20 条并对越界页码自动钳制', () => {
  assert.equal(BATCH_PAGE_SIZE, 20);
  const page1 = paginateBatchItems(sampleItems, 1);
  assert.equal(page1.totalPages, 2);
  assert.equal(page1.items.length, 20);
  assert.equal(page1.items[0].share_id, 'share-1');

  const page2 = paginateBatchItems(sampleItems, 2);
  assert.equal(page2.items.length, 5);
  assert.equal(page2.startIndex, 20);
  assert.equal(page2.items[0].share_id, 'share-21');

  const clampedHigh = paginateBatchItems(sampleItems, 99);
  assert.equal(clampedHigh.page, 2);
  const clampedLow = paginateBatchItems(sampleItems, 0);
  assert.equal(clampedLow.page, 1);
});

test('跨页前后导航在边界返回 null 且页码定位准确', () => {
  const first = getAdjacentShareIds(sampleItems, 'share-1');
  assert.deepEqual(first, { index: 0, total: 25, prevShareId: null, nextShareId: 'share-2' });

  const boundary = getAdjacentShareIds(sampleItems, 'share-20');
  assert.deepEqual(boundary, { index: 19, total: 25, prevShareId: 'share-19', nextShareId: 'share-21' });
  assert.equal(pageForShareId(sampleItems, 'share-20'), 1);
  assert.equal(pageForShareId(sampleItems, 'share-21'), 2);

  const last = getAdjacentShareIds(sampleItems, 'share-25');
  assert.deepEqual(last, { index: 24, total: 25, prevShareId: 'share-24', nextShareId: null });
});

test('修复草稿脏状态判定与附件元信息格式化准确', () => {
  assert.equal(isRepairDraftDirty({ description: '   ', version: '', commitSha: '', name: '' }), false);
  assert.equal(isRepairDraftDirty({ description: '已修复空指针', version: '', commitSha: '', name: '' }), true);
  assert.equal(formatFileSize(512), '512 B');
  assert.equal(formatFileSize(2048), '2.0 KB');
  assert.equal(formatFileSize(2 * 1024 * 1024), '2.00 MB');
  assert.equal(attachmentTypeLabel('application/pdf', 'a.pdf'), 'PDF');
  assert.equal(attachmentTypeLabel('image/png', 'shot.png'), '图片');
  assert.equal(attachmentTypeLabel('text/plain; charset=utf-8', 'err.log'), '文本');
  assert.equal(isPreviewableContentType('application/pdf'), true);
  assert.equal(isPreviewableContentType('application/zip'), false);
  assert.equal(summarizeBlockText('line1\nline2'), '2 行 · 11 字符');
});

function stripComments(code) {
  return code
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/\/\/.*$/gm, '');
}

test('公开分享目录内全部模块均不触碰持久化存储、Cookie 或控制台日志', async () => {
  const dirUrl = new URL('../src/pages/public/DefectShare/', import.meta.url);
  const entries = (await readdir(dirUrl)).filter((name) => /\.(ts|tsx)$/.test(name));
  assert.ok(entries.length >= 4);

  for (const fileName of entries) {
    const raw = await readFile(new URL(fileName, dirUrl), 'utf8');
    const clean = stripComments(raw);
    assert.doesNotMatch(clean, /\blocalStorage\b/, `${fileName} 不得使用 localStorage`);
    assert.doesNotMatch(clean, /\bsessionStorage\b/, `${fileName} 不得使用 sessionStorage`);
    assert.doesNotMatch(clean, /\bdocument\.cookie\b/, `${fileName} 不得读写 cookie`);
    assert.doesNotMatch(clean, /\bconsole\.(log|info|warn|error|debug)\b/, `${fileName} 不得打印控制台日志`);
  }
});
