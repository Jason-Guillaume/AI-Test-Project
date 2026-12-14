import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, test, type APIRequestContext, type Page } from '@playwright/test';
import { login, testPassword } from './visual-fixture';

const SCREENSHOT_DIR = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../docs/v2/knowledge-center/screenshots',
);
const ADMIN_USER = process.env.E2E_ADMIN_USER ?? 'admin';

const DOC_TITLE = '支付风控与安全规格';
const DOC_V1 = [
  '# 支付清算规则 PaymentRules',
  '单笔支付限额不得超过 50000 元，所有请求必须携带幂等键 `idempotency_key`。',
  '',
  '| 字段 | 类型 | 约束 |',
  '| --- | --- | --- |',
  '| amount | integer | 1..50000 |',
  '| currency | string | CNY / USD |',
  '',
  '```json',
  '{"order_id": "ORD-001", "amount": 1000}',
  '```',
  '',
  '## 风控拦截策略 RiskControl',
  '高风险账户禁止发起跨境转账。',
  '<script>window.__kc_xss = 1;</script>',
  '![恶意追踪图](https://evil.example/tracker.png)',
  '<img src="https://evil.example/pixel.png" alt="pixel" />',
].join('\n');

const DOC_V2 = `${DOC_V1}\n\n## 版本二新增条款\n大额交易必须经过人工二次复核。`;

async function seedKnowledgeProject(api: APIRequestContext) {
  const loginResp = await api.post('/api/v1/auth/login', {
    data: { username: ADMIN_USER, password: testPassword() },
  });
  expect(loginResp.ok(), '管理员登录').toBeTruthy();
  const { access_token } = await loginResp.json();
  const headers = { Authorization: `Bearer ${access_token}` };
  const suffix = Date.now().toString(36);

  const orgResp = await api.post('/api/v1/organizations', {
    headers,
    data: { name: `知识中心验收组织-${suffix}`, slug: `kc-e2e-${suffix}` },
  });
  expect(orgResp.ok(), '创建验收组织').toBeTruthy();
  const { id: organization_id } = await orgResp.json();

  const projResp = await api.post('/api/v1/projects', {
    headers,
    data: { name: `知识中心验收项目-${suffix}`, key: `KC${suffix.slice(-6).toUpperCase()}`, organization_id },
  });
  expect(projResp.ok(), '创建验收项目').toBeTruthy();
  const { id: projectId } = await projResp.json();

  const kbResp = await api.post(`/api/v1/projects/${projectId}/knowledge/bases`, {
    headers,
    data: { name: '风控规格知识库', category: 'requirement', description: 'E2E 验收知识库', is_default: true },
  });
  expect(kbResp.ok(), '创建验收知识库').toBeTruthy();
  const kb = await kbResp.json();

  const docResp = await api.post(`/api/v1/projects/${projectId}/knowledge/documents`, {
    headers,
    data: {
      title: DOC_TITLE,
      category: 'requirement',
      knowledge_base_id: kb.id,
      content: DOC_V1,
      async_index: false,
    },
  });
  expect(docResp.ok(), '创建 v1 文档').toBeTruthy();
  const doc = await docResp.json();

  const updResp = await api.patch(`/api/v1/projects/${projectId}/knowledge/documents/${doc.id}`, {
    headers,
    data: { content: DOC_V2, change_note: '新增人工复核条款' },
  });
  expect(updResp.ok(), '更新为 v2 文档').toBeTruthy();

  return { projectId: Number(projectId), kbId: Number(kb.id), kbName: String(kb.name), docId: Number(doc.id) };
}

async function assertNoHorizontalOverflow(page: Page, selector?: string, tolerancePx = 4) {
  const metrics = await page.evaluate((sel) => {
    const el = sel ? document.querySelector<HTMLElement>(sel) : document.documentElement;
    return {
      scrollWidth: el ? el.scrollWidth : 0,
      clientWidth: el ? el.clientWidth : 0,
    };
  }, selector);
  expect(metrics.scrollWidth, `横向溢出(${selector ?? 'document'}): ${JSON.stringify(metrics)}`).toBeLessThanOrEqual(
    metrics.clientWidth + tolerancePx,
  );
}

test('知识中心全链路浏览器验收（概览/三栏阅读/安全防XSS/检索跳转/配置/响应式与主题）', async ({ page, request }) => {
  fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  page.on('pageerror', (err) => pageErrors.push(err.message));
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text());
  });

  const seeded = await seedKnowledgeProject(request);

  await page.setViewportSize({ width: 1440, height: 900 });
  await login(page);
  await page.evaluate((pid) => localStorage.setItem('atp_v2_active_project_id', String(pid)), seeded.projectId);
  await page.goto('/workspace/knowledge');
  await expect(page.getByRole('heading', { name: '知识中心', exact: true })).toBeVisible();

  // 1. 知识概览：KPI 真实计数（无 NaN）、全部知识库不回弹、主题卡跳转知识浏览
  await expect(page.getByText('关键词文档覆盖率')).toBeVisible();
  await expect(page.getByText('摘要文档覆盖率')).toBeVisible();
  await expect(page.locator('body')).not.toContainText('NaN');

  const baseSelect = page.getByLabel('知识库范围').first();
  await baseSelect.click();
  await page.locator('.ant-select-item-option').filter({ hasText: '全部知识库' }).first().click();
  await expect(page.getByText('当前范围：项目全部知识库')).toBeVisible();
  await page.waitForTimeout(300);
  await expect(page.getByText('当前范围：项目全部知识库')).toBeVisible();
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'overview-desktop.png'), fullPage: false });

  // 点击主题卡片进入「知识浏览」
  await page.locator('.ant-card').filter({ hasText: '知识主题导航' }).locator('.ant-card-hoverable').first().click();
  await expect(page.getByRole('tab', { name: '知识浏览', selected: true })).toBeVisible();

  // 2. 知识浏览：三栏布局、章节树、四视角切换、安全防 XSS/外链图、页码不可用、SuperAgent 交接
  const browsePane = page.locator('.ant-tabs-tabpane-active').first();
  await expect(browsePane.getByText(DOC_TITLE).first()).toBeVisible();
  await browsePane.getByText(DOC_TITLE).first().click();
  await expect(browsePane.getByText('支付清算规则 PaymentRules').first()).toBeVisible();
  await expect(browsePane.getByText('页码不可用').first()).toBeVisible();
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'reader-three-pane.png'), fullPage: false });

  await browsePane.getByRole('tab', { name: '文档原文' }).click();
  await expect(browsePane.getByText('已拦截外链图片自动加载：').first()).toBeVisible();
  const xssValue = await page.evaluate(() => (window as unknown as { __kc_xss?: unknown }).__kc_xss);
  expect(xssValue).toBeUndefined();
  const evilImgCount = await page.locator('img[src*="evil.example"]').count();
  expect(evilImgCount).toBe(0);
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'reader-original-safe.png'), fullPage: false });

  await browsePane.getByRole('tab', { name: /原始切片/ }).click();
  await expect(browsePane.getByText(/单笔支付限额|支付清算规则/).first()).toBeVisible();

  await browsePane.getByRole('tab', { name: /版本对比/ }).click();
  await expect(browsePane.getByText(/版本二新增条款|v1|v2/).first()).toBeVisible();

  // SuperAgent 交接动作：触发 /handoff/preview 并打开 SuperAgent 面板
  const handoffCard = browsePane.locator('.ant-card').filter({ hasText: '交接给 SuperAgent' });
  await expect(handoffCard).toBeVisible();
  await handoffCard.getByRole('button').first().click();
  await expect(page.getByText(/已交接「.*」作用域清单至 SuperAgent/)).toBeVisible();
  const closeSuperAgentBtn = page.getByRole('button', { name: '收起 SuperAgent 面板' });
  await expect(closeSuperAgentBtn).toBeVisible();
  await closeSuperAgentBtn.click();

  // 3. 文档管理
  await page.getByRole('tab', { name: '文档管理', exact: true }).click();
  await expect(page.locator('.ant-tabs-tabpane-active').first().getByText(DOC_TITLE).first()).toBeVisible();

  // 4. 检索调试 -> 在阅读器中打开
  await page.getByRole('tab', { name: '检索调试', exact: true }).click();
  await page.getByLabel('检索查询词').fill('支付清算');
  await page.getByRole('button', { name: '执行检索' }).click();
  const openInReaderBtn = page.getByRole('button', { name: '在阅读器中打开' }).first();
  await expect(openInReaderBtn).toBeVisible();
  await openInReaderBtn.click();
  await expect(page.getByRole('tab', { name: '知识浏览', selected: true })).toBeVisible();

  // 5. 知识配置：选择具体知识库，校验摘要模型选择器与默认关闭的自动摘要开关
  await page.getByRole('tab', { name: '知识配置', exact: true }).click();
  await baseSelect.click();
  const kbOption = page
    .locator('.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option')
    .filter({ hasText: seeded.kbName })
    .first();
  await expect(kbOption).toBeVisible();
  await kbOption.click();
  await expect(baseSelect).toContainText(seeded.kbName);
  await expect(page.getByText('知识摘要模型（仅允许 Chat 类型模型，留空则继承组织默认）')).toBeVisible();
  const autoSummarizeSwitch = page.locator('#auto_summarize');
  await expect(autoSummarizeSwitch).toBeVisible();
  await expect(autoSummarizeSwitch).toHaveAttribute('aria-checked', 'false');
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'settings-summary-model.png'), fullPage: false });

  // 6. 响应式与深浅色主题（AC20）
  await page.getByRole('tab', { name: '知识浏览', exact: true }).click();
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.waitForTimeout(300);
  await assertNoHorizontalOverflow(page);
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'reader-responsive-1024.png'), fullPage: false });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(300);
  await assertNoHorizontalOverflow(page);
  await expect(page.getByRole('button', { name: /目录与章节/ })).toBeVisible();
  const v2ShotDir = path.resolve(process.cwd(), '../docs/v2/knowledge-center-v2/screenshots');
  fs.mkdirSync(v2ShotDir, { recursive: true });
  await page.screenshot({ path: path.join(v2ShotDir, 'responsive-header-390.png'), fullPage: false });
  await page.screenshot({ path: path.join(v2ShotDir, 'reader-responsive-1024.png'), fullPage: false });

  await page.setViewportSize({ width: 320, height: 568 });
  await page.waitForTimeout(300);
  await assertNoHorizontalOverflow(page);

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByRole('button', { name: '切换主题' }).click();
  await page.getByRole('menuitem', { name: '深色主题' }).click();
  await page.waitForTimeout(200);
  await page.getByRole('button', { name: '切换主题' }).click();
  await page.getByRole('menuitem', { name: '浅色主题' }).click();

  expect(pageErrors, `存在未捕获页面异常: ${pageErrors.join('; ')}`).toEqual([]);
  expect(consoleErrors, `存在控制台错误: ${consoleErrors.join('; ')}`).toEqual([]);
});
