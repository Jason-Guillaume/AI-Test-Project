import { expect, test, type APIRequestContext } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { createVisualProject, login, openProject } from './visual-fixture';

async function setupControlledModels(api: APIRequestContext, projectId: number, headers: Record<string, string>) {
  const { organization_id: orgId } = await (
    await api.get(`/api/v1/projects/${projectId}`, { headers })
  ).json();
  const fast = await api.post(`/api/v1/organizations/${orgId}/models`, {
    headers,
    data: { name: '快响应协调模型', provider: 'test_double', model_id: 'usability-fast', routing_tags: ['fast_chat'], is_default: true },
  });
  expect(fast.ok()).toBeTruthy();
  const worker = await api.post(`/api/v1/organizations/${orgId}/models`, {
    headers,
    data: { name: '专家执行模型', provider: 'test_double', model_id: 'usability-worker', routing_tags: ['reasoning', 'coding'], is_default: false },
  });
  expect(worker.ok()).toBeTruthy();
  return Number(orgId);
}

test('对话优先首页、零任务污染追问、任务过渡、窄屏与双主题验收', async ({ page, request }) => {
  const pageErrors: string[] = [];
  page.on('pageerror', (err) => pageErrors.push(err.message));

  const project = await createVisualProject(request);
  await setupControlledModels(request, project.id, project.headers);
  const shotDir = process.env.E2E_SCREENSHOT_DIR;
  if (shotDir) mkdirSync(shotDir, { recursive: true });

  await page.setViewportSize({ width: 1440, height: 900 });
  await login(page);
  await openProject(page, project.id);

  // 1. 进入 AI 对话首页：无需任何前置表单配置，隐藏冗余右侧 SuperAgent 助手按钮
  await page.goto('/workspace/ai/new');
  await expect(page.getByRole('heading', { name: '今天想测试什么？' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'SuperAgent' })).toHaveCount(0);
  if (shotDir) await page.screenshot({ path: join(shotDir, 'chat-home-light-1440.png') });

  // 2. 模板点击在存在未发送草稿时弹出确认框，不静默覆盖
  const composer = page.getByLabel('向 SuperAgent 提问或描述测试任务');
  await composer.fill('我刚输入的一段草稿');
  await page.getByRole('button', { name: /检查接口覆盖/ }).click();
  await expect(page.locator('.ant-modal-confirm-title', { hasText: '输入框中已有未发送内容' })).toBeVisible();
  await page.getByRole('button', { name: '保留当前草稿' }).click();
  await expect(composer).toHaveValue('我刚输入的一段草稿');

  // 3. 普通问答直接回车发送，收到真实流式回复，且我的任务（execution_only）无执行任务污染
  const persistedReplies = page.locator('.atp-chat-bubble[data-role="assistant"]:not([data-streaming="true"])');
  await composer.fill('请解释接口幂等性测试的核心关注点');
  await composer.press('Enter');
  await expect(persistedReplies).toHaveCount(1, { timeout: 20_000 });
  const tasksAfterQa = await (
    await request.get(`/api/v1/projects/${project.id}/superagent/tasks?execution_only=true`, { headers: project.headers })
  ).json();
  expect(tasksAfterQa).toHaveLength(0);

  // 4. 在同一对话内追问并刷新页面验证会话历史持久化
  await expect(page.getByRole('button', { name: '发送' })).toBeVisible();
  await composer.fill('再补充两个边界场景示例');
  await composer.press('Enter');
  await expect(persistedReplies).toHaveCount(2, { timeout: 20_000 });
  await page.reload();
  await expect(persistedReplies).toHaveCount(2, { timeout: 20_000 });

  // 5. 切换深色主题并在 1024/1440/1920 视口校验无横向溢出
  await page.getByRole('button', { name: '切换主题' }).click();
  await page.getByRole('menuitem', { name: '深色主题' }).click();
  if (shotDir) await page.screenshot({ path: join(shotDir, 'chat-conversation-dark-1440.png') });
  for (const width of [1024, 1440, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width + 2);
  }
  await page.getByRole('button', { name: '切换主题' }).click();
  await page.getByRole('menuitem', { name: '浅色主题' }).click();

  expect(pageErrors).toEqual([]);
});

test('业务页持久上下文助手、友好上下文名称、刷新恢复与跨项目隔离', async ({ page, request }) => {
  const pageErrors: string[] = [];
  page.on('pageerror', (err) => pageErrors.push(err.message));

  const projectA = await createVisualProject(request);
  const orgId = await setupControlledModels(request, projectA.id, projectA.headers);

  // 在项目 A 中创建 2 条真实测试用例
  for (const title of ['订单重复提交幂等校验', '订单异常金额拦截']) {
    const resp = await request.post(`/api/v1/projects/${projectA.id}/test-cases`, {
      headers: projectA.headers,
      data: { title, case_type: 'api', priority: 'P1', expected_result: '返回预期状态码' },
    });
    expect(resp.ok()).toBeTruthy();
  }

  // 创建隔离项目 B
  const projBResp = await request.post('/api/v1/projects', {
    headers: projectA.headers,
    data: { name: '跨项目隔离验证项目B', key: `ISOB${Date.now().toString(36).toUpperCase().slice(-4)}`, organization_id: orgId },
  });
  expect(projBResp.ok()).toBeTruthy();
  const projectBId = Number((await projBResp.json()).id);

  const shotDir = process.env.E2E_SCREENSHOT_DIR;
  if (shotDir) mkdirSync(shotDir, { recursive: true });

  await page.setViewportSize({ width: 1440, height: 900 });
  await login(page);
  await openProject(page, projectA.id);

  // 打开测试用例页：侧栏默认收起，通过顶栏 SuperAgent 按钮呼出，展示友好上下文名（无原始路由/鉴权术语）
  await page.goto('/workspace/test-cases');
  await expect(page.getByText('订单重复提交幂等校验')).toBeVisible();
  const panel = page.getByRole('complementary', { name: 'SuperAgent 上下文助手' });
  await expect(panel).toHaveCount(0);
  await page.getByRole('button', { name: 'SuperAgent' }).click();
  await expect(panel).toBeVisible();
  await expect(panel.getByText('服务端二次鉴权')).toHaveCount(0);
  await expect(panel.getByText('/workspace/test-cases')).toHaveCount(0);

  // 原地多轮对话且不强制跳转离开业务页
  const panelPersistedReplies = panel.locator('.atp-chat-bubble[data-role="assistant"]:not([data-streaming="true"])');
  const panelInput = panel.getByLabel('向 SuperAgent 上下文助手提问');
  await panelInput.fill('当前订单用例缺少哪些状态流转场景？');
  await panelInput.press('Enter');
  await expect(panelPersistedReplies).toHaveCount(1, { timeout: 20_000 });
  await expect(page).toHaveURL(/\/workspace\/test-cases$/);
  if (shotDir) await page.screenshot({ path: join(shotDir, 'context-assistant-1440.png') });

  // 刷新后恢复同一对话
  await page.reload();
  await expect(panelPersistedReplies).toHaveCount(1, { timeout: 20_000 });

  // 切换到项目 B：绝不暴露项目 A 的对话历史
  await page.evaluate((pid) => localStorage.setItem('atp_v2_active_project_id', String(pid)), projectBId);
  await page.reload();
  await expect(panel).toBeVisible();
  await expect(panel.getByText('当前订单用例缺少哪些状态流转场景')).toHaveCount(0);
  await expect(panelPersistedReplies).toHaveCount(0);

  expect(pageErrors).toEqual([]);
});

test('三栏协作工作台：可折叠右栏、诊断页签与结构化草稿编辑入库', async ({ page, request }) => {
  const pageErrors: string[] = [];
  page.on('pageerror', (err) => pageErrors.push(err.message));

  const project = await createVisualProject(request);
  await setupControlledModels(request, project.id, project.headers);
  const shotDir = process.env.E2E_SCREENSHOT_DIR;
  if (shotDir) mkdirSync(shotDir, { recursive: true });

  // 创建一个多节点协作任务（并行执行 + 生成草稿）
  const created = await request.post(`/api/v1/projects/${project.id}/superagent/tasks`, {
    headers: project.headers,
    data: {
      goal: '并行分析接口契约并生成用例草稿',
      mode: 'execute',
      nodes: [
        { node_key: 'api_check', title: '契约检查', role_template: 'api_analyst', inputs: { skip_artifact: true } },
        { node_key: 'case_gen', title: '用例设计', role_template: 'case_designer' },
      ],
    },
  });
  expect(created.status()).toBe(201);
  const taskId = Number((await created.json()).task.id);
  await expect.poll(async () => {
    const resp = await request.get(`/api/v1/projects/${project.id}/superagent/tasks/${taskId}`, { headers: project.headers });
    return (await resp.json()).task.phase;
  }, { timeout: 30_000 }).toBe('completed');

  await page.setViewportSize({ width: 1440, height: 900 });
  await login(page);
  await openProject(page, project.id);
  await page.goto(`/workspace/ai/workbench/${taskId}`);

  // 验证右栏默认展开，可查看执行监控、诊断与草稿，并可折叠/重新展开
  await expect(page.getByRole('tab', { name: /执行监控/ })).toBeVisible();
  await expect(page.getByRole('tab', { name: '诊断' })).toBeVisible();
  if (shotDir) await page.screenshot({ path: join(shotDir, 'workbench-collaboration-1440.png') });

  await page.getByRole('tab', { name: /草稿/ }).click();
  await expect(page.getByRole('button', { name: /审核入库/ })).toBeVisible();
  if (shotDir) await page.screenshot({ path: join(shotDir, 'workbench-draft-editor-1440.png') });

  await page.getByRole('button', { name: '收起任务工作区' }).click();
  await expect(page.getByRole('button', { name: '展开任务工作区' })).toBeVisible();
  await page.getByRole('button', { name: '展开任务工作区' }).click();
  await expect(page.getByRole('tab', { name: /执行监控/ })).toBeVisible();

  await page.setViewportSize({ width: 1024, height: 900 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(1026);
  if (shotDir) await page.screenshot({ path: join(shotDir, 'workbench-narrow-1024.png') });

  expect(pageErrors).toEqual([]);
});
