// 缺陷飞书分享闭环。
// 飞书 Webhook 指向本机桩，不代表真实飞书租户已经联调通过。
import { expect, request, test, type Page } from '@playwright/test';
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';

const API = process.env.E2E_API_URL ?? 'http://127.0.0.1:8101/api/v1';
const ADMIN = process.env.E2E_ADMIN_USERNAME ?? 'e2e-admin';
const PASSWORD = process.env.E2E_ADMIN_PASSWORD ?? '';

async function loginThroughUi(page: Page) {
  await page.goto('/login');
  await page.getByPlaceholder('请输入用户名').fill(ADMIN);
  await page.getByPlaceholder('请输入密码').fill(PASSWORD);
  await page.getByRole('button', { name: /登录/ }).click();
  await page.waitForURL((url) => !url.pathname.includes('/login'));
}

async function selectHeaderProject(page: Page, projectName: string) {
  await page.locator('.app-scope-select').click();
  await page.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({ hasText: projectName }).first().click();
}

test('tester pushes a defect and a developer resolves it without logging in', async ({ page, browser }) => {
  test.skip(!PASSWORD, '需要 E2E_ADMIN_PASSWORD 才能登录隔离环境');
  const received: string[] = [];
  const hook = createServer((req, response) => {
    const chunks: Buffer[] = [];
    req.on('data', (chunk) => chunks.push(Buffer.from(chunk)));
    req.on('end', () => {
      received.push(Buffer.concat(chunks).toString('utf8'));
      response.writeHead(200, { 'Content-Type': 'application/json' });
      response.end(JSON.stringify({ code: 0, msg: 'success' }));
    });
  });
  await new Promise<void>((resolve) => hook.listen(0, '127.0.0.1', resolve));
  const port = (hook.address() as AddressInfo).port;
  try {
    const api = await request.newContext();
    const login = await api.post(`${API}/login`, { data: { username: ADMIN, password: PASSWORD } });
    expect(login.ok()).toBeTruthy();
    const token = (await login.json()).access_token as string;
    const authenticated = await request.newContext({ extraHTTPHeaders: { Authorization: `Bearer ${token}` } });
    const suffix = Date.now();
    const projectName = `分享项目 ${suffix}`;
    const project = await authenticated.post(`${API}/projects`, { data: { name: projectName } });
    expect(project.status()).toBe(201);
    const projectId = (await project.json()).id as number;
    const channel = await authenticated.post(`${API}/projects/${projectId}/notification-channels`, {
      data: { name: '研发缺陷群', webhook_url: `http://127.0.0.1:${port}/hook`, enabled: true },
    });
    expect(channel.status()).toBe(201);
    const bug = await authenticated.post(`${API}/bugs`, {
      data: {
        project_id: projectId, title: `登录接口 500 ${suffix}`, description: '登录接口返回 500',
        severity: 4, status: '待确认', steps_to_reproduce: '调用登录接口', environment: 'test',
      },
    });
    expect(bug.status()).toBe(201);
    const bugId = (await bug.json()).id as number;
    await loginThroughUi(page);
    await selectHeaderProject(page, projectName);
    await page.goto(`/console/defects?bugId=${bugId}`);
    await page.getByRole('dialog').getByRole('button', { name: '推送到飞书', exact: true }).click();
    await page.getByText('研发缺陷群').click();
    await page.getByRole('button', { name: '确认推送' }).click();
    await expect(page.getByText('已推送到')).toBeVisible();
    const shareUrl = await page.locator('.ant-typography').filter({ hasText: '/public/defects/share/' }).first().innerText();
    const guest = await browser.newContext();
    const guestPage = await guest.newPage();
    await guestPage.goto(shareUrl);
    await expect(guestPage.getByText(`登录接口 500 ${suffix}`)).toBeVisible();
    await guestPage.locator('header').getByRole('button', { name: /提交修复/ }).click();
    await guestPage.getByPlaceholder('请填写修复说明').fill('已经修复登录接口异常处理逻辑，修复版本 v1.2.3。');
    await guestPage.getByRole('button', { name: '已解决' }).click();
    await guestPage.getByRole('button', { name: '确认已解决' }).click();
    await expect(guestPage.locator('header').getByText('当前状态：已修复')).toBeVisible();
    await guest.close();
    await page.reload();
    await expect(page.getByText('已经修复登录接口异常处理逻辑')).toBeVisible();
    await page.getByRole('button', { name: '回归通过' }).click();
    await page.getByLabel('验证结论').fill('登录接口 500 回归验证通过');
    await page.getByRole('button', { name: '确认回归通过' }).click();
    await expect(page.getByText('已回归通过')).toBeVisible();
    expect(received.length).toBeGreaterThan(0);
    expect(received.join('')).toContain('/public/defects/share/');
  } finally {
    await new Promise<void>((resolve, reject) => hook.close((error) => error ? reject(error) : resolve()));
  }
});

test('batch share sends one card and previews only its authorized attachments', async ({ browser }) => {
  test.skip(!PASSWORD, '需要 E2E_ADMIN_PASSWORD 才能登录隔离环境');
  const received: string[] = [];
  const hook = createServer((req, response) => {
    const chunks: Buffer[] = [];
    req.on('data', (chunk) => chunks.push(Buffer.from(chunk)));
    req.on('end', () => {
      received.push(Buffer.concat(chunks).toString('utf8'));
      response.writeHead(200, { 'Content-Type': 'application/json' });
      response.end(JSON.stringify({ code: 0, msg: 'success' }));
    });
  });
  await new Promise<void>((resolve) => hook.listen(0, '127.0.0.1', resolve));
  const port = (hook.address() as AddressInfo).port;
  const api = await request.newContext();
  let authenticated: Awaited<ReturnType<typeof request.newContext>> | undefined;
  let uiContext: Awaited<ReturnType<typeof browser.newContext>> | undefined;
  let guest: Awaited<ReturnType<typeof browser.newContext>> | undefined;
  try {
    const login = await api.post(`${API}/login`, { data: { username: ADMIN, password: PASSWORD } });
    expect(login.ok()).toBeTruthy();
    const token = (await login.json()).access_token as string;
    authenticated = await request.newContext({ extraHTTPHeaders: { Authorization: `Bearer ${token}` } });
    const suffix = Date.now();
    const projectName = `批次分享项目 ${suffix}`;
    const project = await authenticated.post(`${API}/projects`, { data: { name: projectName } });
    expect(project.status()).toBe(201);
    const projectId = (await project.json()).id as number;
    const channel = await authenticated.post(`${API}/projects/${projectId}/notification-channels`, {
      data: { name: '批次研发群', webhook_url: `http://127.0.0.1:${port}/hook`, enabled: true },
    });
    expect(channel.status()).toBe(201);
    for (let index = 0; index < 11; index += 1) {
      const created = await authenticated.post(`${API}/bugs`, { data: {
        project_id: projectId,
        title: index === 10 ? `支付响应异常 ${suffix}` : `库存接口问题 ${suffix}-${index}`,
        category: '接口', severity: 4,
        expected_result: index === 10 ? '应返回 200\n并包含订单状态' : undefined,
        actual_result: index === 10 ? '实际返回 500' : undefined,
      } });
      expect(created.status()).toBe(201);
    }
    const firstPage = await authenticated.get(`${API}/bugs`, { params: { project_id: projectId, page: 1, page_size: 10 } });
    const secondPage = await authenticated.get(`${API}/bugs`, { params: { project_id: projectId, page: 2, page_size: 10 } });
    expect(firstPage.ok()).toBeTruthy();
    expect(secondPage.ok()).toBeTruthy();
    const firstItems = (await firstPage.json()).items as Array<{ id: number; title: string }>;
    const firstVisible = firstItems.find((item) => item.title.startsWith('支付响应异常'))!;
    const secondVisible = ((await secondPage.json()).items as Array<{ id: number; title: string }>)[0];
    expect(firstVisible).toBeTruthy();
    expect(secondVisible).toBeTruthy();
    const firstId = firstVisible.id;
    const uploaded = await authenticated.post(`${API}/bugs/${firstId}/attachments`, {
      multipart: { file: { name: 'evidence.txt', mimeType: 'text/plain', buffer: Buffer.from('safe evidence\nsecond line') } },
    });
    expect(uploaded.status()).toBe(201);

    uiContext = await browser.newContext();
    const uiPage = await uiContext.newPage();
    await loginThroughUi(uiPage);
    await selectHeaderProject(uiPage, projectName);
    await uiPage.goto('/console/defects');
    const firstRow = uiPage.getByRole('row').filter({ hasText: firstVisible.title });
    await expect(firstRow).toBeVisible();
    await firstRow.getByRole('checkbox').check();
    await uiPage.locator('.ant-pagination-next').click();
    const secondRow = uiPage.getByRole('row').filter({ hasText: secondVisible.title });
    await expect(secondRow).toBeVisible();
    await secondRow.getByRole('checkbox').check();
    await uiPage.getByRole('button', { name: '批量推送到飞书（2）' }).click();
    await uiPage.getByRole('dialog').getByRole('radio', { name: /批次研发群/ }).click();
    await uiPage.getByRole('button', { name: '确认推送' }).click();
    const shareUrl = await uiPage.getByLabel('批次分享链接').inputValue();
    expect(shareUrl).toContain('/public/defects/share/batch/');
    expect(received).toHaveLength(1);
    const card = JSON.parse(received[0]) as { card: { elements: Array<{ tag: string; actions?: unknown[] }> } };
    const actionRows = card.card.elements.filter((element) => element.tag === 'action');
    expect(actionRows).toHaveLength(1);
    expect(actionRows[0].actions).toHaveLength(1);

    await uiContext.close();
    guest = await browser.newContext();
    const guestPage = await guest.newPage();
    await guestPage.goto(shareUrl);
    await expect(guestPage.getByRole('heading', { name: new RegExp(firstVisible.title) })).toBeVisible();
    await expect(guestPage.getByText('应返回 200')).toBeVisible();
    await expect(guestPage.getByText('实际返回 500')).toBeVisible();
    // 附件默认不自动下载，点击预览后才读取并展示内容。
    await expect(guestPage.getByText('evidence.txt')).toBeVisible();
    expect(await guestPage.locator('body').innerText()).not.toContain('safe evidence');
    await guestPage.getByRole('button', { name: '预览' }).click();
    await expect(guestPage.getByText('safe evidence')).toBeVisible();
    await guestPage.getByRole('button', { name: new RegExp(`BUG-${secondVisible.id}`) }).click();
    await expect(guestPage.getByRole('heading', { name: new RegExp(secondVisible.title) })).toBeVisible();
    expect(await guestPage.locator('body').innerText()).not.toContain('safe evidence');
  } finally {
    await guest?.close();
    await uiContext?.close();
    await authenticated?.dispose();
    await api.dispose();
    await new Promise<void>((resolve, reject) => hook.close((error) => error ? reject(error) : resolve()));
  }
});

// 以下用例通过 Playwright 路由桩构造确定性的批次、慢响应、附件与权限边界场景，
// 覆盖飞书手机端与桌面端的核心阅读、网络请求约束、并发防串条及键盘可访问性。

const SAMPLE_PDF = Buffer.from(
  '%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n',
  'utf8',
);

test('手机端批次页清单阶段零详情与附件请求，第 2 页阅读 PDF 后返回恢复原位与焦点', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });

  const items = Array.from({ length: 30 }, (_, index) => {
    const num = index + 1;
    const isTargetGroup = num <= 25;
    return {
      share_id: `m-share-${num}`,
      bug_no: `BUG-${2000 + num}`,
      title: isTargetGroup
        ? `支付结算长标题回归缺陷：弱网连点确认后订单状态未刷新且对账单延迟同步（第 ${num} 条）`
        : `库存同步一般告警：缓存过期后偶发旧值展示（第 ${num} 条）`,
      severity_label: isTargetGroup ? '严重' : '一般',
      status: num % 2 === 0 ? '处理中' : '待确认',
    };
  });
  const byId = new Map(items.map((item) => [item.share_id, item]));

  let detailRequests = 0;
  const requestedDetailShareIds = new Set<string>();
  let viewRequests = 0;
  let attachmentRequests = 0;

  await page.route('**/api/v1/public/defect-shares/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/batches/mobile-batch')) {
      await route.fulfill({ json: { batch_state: 'active', expires_at: null, items } });
      return;
    }
    if (path.includes('/attachments/')) {
      attachmentRequests += 1;
      await route.fulfill({ status: 200, contentType: 'application/pdf', body: SAMPLE_PDF });
      return;
    }
    if (path.endsWith('/views')) {
      viewRequests += 1;
      await route.fulfill({ status: 204, body: '' });
      return;
    }
    const match = path.match(/\/batches\/mobile-batch\/items\/([^/]+)$/);
    if (match) {
      detailRequests += 1;
      requestedDetailShareIds.add(match[1]);
      const item = byId.get(match[1])!;
      await route.fulfill({
        json: {
          share_state: 'active',
          live_status: item.status,
          allow_resolve: true,
          can_submit: true,
          expires_at: null,
          identity_note: '外部提交人身份为自报，未经平台登录认证。',
          resolution: null,
          content: {
            bug_no: item.bug_no,
            title: item.title,
            severity_label: item.severity_label,
            status: item.status,
            project_name: '结算中心',
            environment: 'staging',
            description: `问题正文：${item.bug_no} 在弱网连点支付后状态未更新。`,
            actual_result: '页面仍停留在待支付。',
            expected_result: '2 秒内自动刷新为已支付。',
            steps_to_reproduce: '1. 打开订单\n2. 连续点击支付两次',
            api_method: 'POST',
            api_url: 'https://api.example.com/v1/orders/pay/very-long-segment-for-mobile-wrap-check',
            api_request_body: '{"order_id":"ORD-1","retry":true}',
            api_response: '{"code":500,"msg":"duplicate lock"}',
            sources: [{ type: 'run', id: 1 }],
            attachments: [
              { id: 501, filename: `${item.bug_no}-evidence.pdf`, size: SAMPLE_PDF.length, content_type: 'application/pdf', available: true },
            ],
          },
        },
      });
      return;
    }
    await route.fulfill({ status: 404, json: { message: 'not found' } });
  });

  await page.goto('/public/defects/share/batch/mobile-batch#token=mobile-tok-1');
  await expect(page.getByText('本次分享的缺陷（30）')).toBeVisible();
  // 清单阶段绝不预加载详情、不记录访问、不下载附件。
  await page.waitForTimeout(250);
  expect(detailRequests).toBe(0);
  expect(viewRequests).toBe(0);
  expect(attachmentRequests).toBe(0);

  // 搜索“支付结算”匹配 25 条（2 页），验证无匹配清除筛选再切回目标搜索。
  const searchInput = page.getByLabel('搜索缺陷编号或标题');
  await searchInput.fill('不存在的关键词');
  await expect(page.getByText('没有符合筛选条件的缺陷')).toBeVisible();
  await page.getByRole('button', { name: '清除筛选' }).click();
  await expect(searchInput).toHaveValue('');

  await searchInput.fill('支付结算');
  await expect(page.getByText('匹配 25 条')).toBeVisible();
  // 翻到第 2 页（条目 21–25），滚动到第 24 条（BUG-2024）并记录进入前位置。
  await page.locator('.ant-pagination-next button').click();
  const targetRow = page.getByRole('button', { name: /BUG-2024/ });
  await expect(targetRow).toBeVisible();
  await targetRow.scrollIntoViewIfNeeded();
  const scrollBeforeOpen = await page.locator('html').evaluate((root) => root.ownerDocument.defaultView?.scrollY ?? root.scrollTop);
  const boxBeforeOpen = await targetRow.boundingBox();
  expect(boxBeforeOpen).not.toBeNull();

  await targetRow.click();
  await expect(page.getByRole('heading', { name: /BUG-2024/ })).toBeVisible();
  await expect(page.getByText('第 24 / 25 条')).toBeVisible();
  // 详情加载后：只请求了点选的这一条（不预取其他条目），且预览前附件请求仍为 0。
  expect(Array.from(requestedDetailShareIds)).toEqual(['m-share-24']);
  expect(attachmentRequests).toBe(0);

  // 问题正文必须排在基本信息、接口信息、附件和测试证据之前，且长请求体默认收起。
  const headings = await page.locator('h4').allTextContents();
  const problemIdx = headings.findIndex((t) => t.includes('问题详情'));
  const metaIdx = headings.findIndex((t) => t.includes('基本信息'));
  const apiIdx = headings.findIndex((t) => t.includes('接口信息'));
  const attIdx = headings.findIndex((t) => t.includes('附件'));
  const evIdx = headings.findIndex((t) => t.includes('测试证据'));
  expect(problemIdx >= 0 && problemIdx < metaIdx && metaIdx < apiIdx && apiIdx < attIdx && attIdx < evIdx).toBe(true);
  await expect(page.getByText('"duplicate lock"')).toBeHidden();

  // 点击 PDF 预览后才发起 1 次附件请求并渲染受沙箱保护的 iframe。
  await page.getByRole('button', { name: '预览' }).click();
  await expect(page.locator('iframe.public-defect-pdf[sandbox=""]')).toBeVisible();
  expect(attachmentRequests).toBe(1);
  expect(await page.locator('html').evaluate((root) => root.scrollWidth)).toBeLessThanOrEqual(390);

  // 返回清单：搜索词、第 2 页、滚动位置与焦点均恢复，原条目仍在原位可见。
  await page.getByRole('button', { name: '返回清单' }).click();
  await expect(searchInput).toHaveValue('支付结算');
  const restoredRow = page.getByRole('button', { name: /BUG-2024/ });
  await expect(restoredRow).toBeVisible();
  await expect(restoredRow).toBeFocused();
  await expect.poll(
    () => page.locator('html').evaluate((root) => root.ownerDocument.defaultView?.scrollY ?? root.scrollTop),
  ).toBeGreaterThanOrEqual(Math.max(0, scrollBeforeOpen - 20));
  const boxAfterReturn = await restoredRow.boundingBox();
  expect(boxAfterReturn).not.toBeNull();
  expect(Math.abs(boxAfterReturn!.y - boxBeforeOpen!.y)).toBeLessThanOrEqual(36);

  // 跨页前后导航与边界禁用校验：点开第 2 页第 1 条（第 21 条）后点上一条可跨回第 20 条；到末条禁用下一条。
  await page.getByRole('button', { name: /BUG-2021/ }).click();
  await expect(page.getByText('第 21 / 25 条')).toBeVisible();
  await page.getByRole('button', { name: '上一条' }).click();
  await expect(page.getByRole('heading', { name: /BUG-2020/ })).toBeVisible();
  await expect(page.getByText('第 20 / 25 条')).toBeVisible();

  await page.getByRole('button', { name: '返回清单' }).click();
  await expect(page.getByRole('button', { name: /BUG-2020/ })).toBeVisible();
  await page.locator('.ant-pagination-next button').click();
  await page.getByRole('button', { name: /BUG-2025/ }).click();
  await expect(page.getByText('第 25 / 25 条')).toBeVisible();
  await expect(page.getByRole('button', { name: '下一条' })).toBeDisabled();
});

test('桌面端连续切换三条防慢响应覆盖、隔离未提交草稿，且附件异常不阻断正文和切换', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });

  const items = [
    { share_id: 'd-1', bug_no: 'BUG-3001', title: '第一条：含已删除附件与未提交修复草稿', severity_label: '致命', status: '处理中' },
    { share_id: 'd-2', bug_no: 'BUG-3002', title: '第二条：慢响应条目（模拟 500ms 延迟）', severity_label: '严重', status: '待确认' },
    { share_id: 'd-3', bug_no: 'BUG-3003', title: '第三条：快响应目标条目', severity_label: '一般', status: '待确认' },
  ];

  await page.route('**/api/v1/public/defect-shares/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/batches/desktop-batch')) {
      await route.fulfill({ json: { batch_state: 'active', expires_at: null, items } });
      return;
    }
    if (path.endsWith('/views')) {
      await route.fulfill({ status: 204, body: '' });
      return;
    }
    if (path.includes('/attachments/901')) {
      await route.fulfill({ status: 404, json: { message: '附件不存在' } });
      return;
    }
    const match = path.match(/\/batches\/desktop-batch\/items\/([^/]+)$/);
    if (match) {
      const id = match[1];
      if (id === 'd-2') {
        await new Promise((resolve) => setTimeout(resolve, 550));
      }
      const item = items.find((entry) => entry.share_id === id)!;
      await route.fulfill({
        json: {
          share_state: 'active',
          live_status: item.status,
          allow_resolve: true,
          can_submit: true,
          expires_at: null,
          identity_note: '外部提交人身份为自报，未经平台登录认证。',
          resolution: null,
          content: {
            bug_no: item.bug_no,
            title: item.title,
            severity_label: item.severity_label,
            description: `正文内容：${item.bug_no}`,
            attachments: id === 'd-1'
              ? [
                  { id: 901, filename: 'missing-on-disk.log', size: 1024, content_type: 'text/plain', available: true },
                  { id: 902, filename: 'already-deleted.png', size: 2048, content_type: 'image/png', available: false },
                ]
              : [],
          },
        },
      });
      return;
    }
    await route.fulfill({ status: 404, json: { message: 'not found' } });
  });

  await page.goto('/public/defects/share/batch/desktop-batch#token=desktop-tok-1');
  await expect(page.getByRole('heading', { name: /BUG-3001/ })).toBeVisible();
  await expect(page.getByText('附件已删除')).toBeVisible();

  // 触发第一条附件读取失败，验证局部报错不阻断正文与后续操作。
  await page.getByRole('button', { name: '预览' }).click();
  await expect(page.getByText('附件已删除或暂时无法读取')).toBeVisible();
  await expect(page.getByText('正文内容：BUG-3001')).toBeVisible();

  // 在第一条输入未提交修复说明。
  await page.locator('header').getByRole('button', { name: /提交修复/ }).click();
  await page.getByPlaceholder('请填写修复说明').fill('第一条的未提交修复草稿');

  // 连续快速切到第二条（慢响应）再切到第三条（快响应）。
  await page.getByRole('button', { name: /BUG-3002/ }).click();
  await page.getByRole('button', { name: /BUG-3003/ }).click();

  await expect(page.getByRole('heading', { name: /BUG-3003/ })).toBeVisible();
  await expect(page.getByText('正文内容：BUG-3003')).toBeVisible();
  // 等待超过第二条慢响应时间，确认第二条迟到响应不会覆盖第三条，且第一条草稿不会串入第三条。
  await page.waitForTimeout(700);
  await expect(page.getByRole('heading', { name: /BUG-3003/ })).toBeVisible();
  expect(await page.locator('body').innerText()).not.toContain('正文内容：BUG-3002');
  await page.locator('header').getByRole('button', { name: /提交修复/ }).click();
  await expect(page.getByPlaceholder('请填写修复说明')).toHaveValue('');

  // 切回第一条：先前未提交的草稿仍完整保留。
  await page.getByRole('button', { name: /BUG-3001/ }).click();
  await expect(page.getByRole('heading', { name: /BUG-3001/ })).toBeVisible();
  await expect(page.getByPlaceholder('请填写修复说明')).toHaveValue('第一条的未提交修复草稿');
});

test('单条链接覆盖授权字段省略、只读态、失效态以及窄屏键盘无横向滚动', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });

  await page.route('**/api/v1/public/defect-shares/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/views')) {
      await route.fulfill({ status: 204, body: '' });
      return;
    }
    if (path.endsWith('/single-readonly')) {
      await route.fulfill({
        json: {
          share_state: 'active',
          live_status: '处理中',
          allow_resolve: false,
          can_submit: false,
          expires_at: null,
          identity_note: '只读分享链接。',
          resolution: null,
          content: {
            bug_no: 'BUG-4001',
            title: '超长无空格中文标题与超长日志不产生横向滚动验证场景',
            description: '仅授权标题与问题描述，其余未授权面板应当省略。\n' + 'LONG_TOKEN_SEGMENT_'.repeat(12),
          },
        },
      });
      return;
    }
    if (path.endsWith('/single-expired')) {
      await route.fulfill({ status: 410, json: { message: '分享链接已过期' } });
      return;
    }
    await route.fulfill({ status: 404, json: { message: '分享链接已撤销或无效' } });
  });

  // 1) 只读链接：展示授权正文，省略未分享面板，不展示批次搜索框和提交修复按钮，320px 无横向溢出。
  await page.goto('/public/defects/share/single-readonly#token=ro-tok');
  await expect(page.getByRole('heading', { name: /BUG-4001/ })).toBeVisible();
  await expect(page.getByText('仅授权标题与问题描述')).toBeVisible();
  await expect(page.getByText('该链接不允许提交修复结果。')).toBeVisible();
  await expect(page.getByRole('button', { name: '提交修复' })).toHaveCount(0);
  await expect(page.getByLabel('搜索缺陷编号或标题')).toHaveCount(0);
  await expect(page.getByRole('heading', { name: '基本信息' })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: '接口信息' })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: '测试证据' })).toHaveCount(0);
  expect(await page.locator('html').evaluate((root) => root.scrollWidth)).toBeLessThanOrEqual(320);

  // 2) 刷新页面后内存凭证清空，提示重新通过飞书链接进入。
  await page.reload();
  await expect(page.getByText('未检测到访问凭证')).toBeVisible();

  // 3) 过期链接（410）与撤销链接（404）分别展示对应提示。
  await page.goto('/public/defects/share/single-expired#token=exp-tok');
  await expect(page.getByText('分享链接已过期')).toBeVisible();

  await page.goto('/public/defects/share/single-revoked#token=rev-tok');
  await expect(page.getByText('分享链接已撤销或无效')).toBeVisible();
});

test('键盘可完成搜索、选中、附件预览与返回，且返回后焦点停留在原条目', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const items = [
    { share_id: 'k-1', bug_no: 'BUG-5001', title: '首页加载白屏', severity_label: '严重', status: '待确认' },
    { share_id: 'k-2', bug_no: 'BUG-5002', title: '键盘可访问性校验目标条目', severity_label: '致命', status: '处理中' },
  ];
  await page.route('**/api/v1/public/defect-shares/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/batches/kbd-batch')) {
      await route.fulfill({ json: { batch_state: 'active', expires_at: null, items } });
      return;
    }
    if (path.endsWith('/views')) {
      await route.fulfill({ status: 204, body: '' });
      return;
    }
    if (path.includes('/attachments/701')) {
      await route.fulfill({ status: 200, contentType: 'text/plain; charset=utf-8', body: 'keyboard preview log' });
      return;
    }
    await route.fulfill({
      json: {
        share_state: 'active',
        live_status: '处理中',
        allow_resolve: false,
        can_submit: false,
        expires_at: null,
        identity_note: '只读。',
        resolution: null,
        content: {
          bug_no: 'BUG-5002',
          title: '键盘可访问性校验目标条目',
          description: '通过键盘进入详情并预览附件。',
          attachments: [
            { id: 701, filename: 'kbd.log', size: 256, content_type: 'text/plain', available: true },
          ],
        },
      },
    });
  });

  await page.goto('/public/defects/share/batch/kbd-batch#token=kbd-tok');
  const search = page.getByLabel('搜索缺陷编号或标题');
  await search.focus();
  await page.keyboard.type('5002');
  const target = page.getByRole('button', { name: /BUG-5002/ });
  await target.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading', { name: /BUG-5002/ })).toBeVisible();

  const previewBtn = page.getByRole('button', { name: '预览' });
  await previewBtn.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByText('keyboard preview log')).toBeVisible();

  const backBtn = page.getByRole('button', { name: '返回清单' });
  await backBtn.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('button', { name: /BUG-5002/ })).toBeFocused();
});
