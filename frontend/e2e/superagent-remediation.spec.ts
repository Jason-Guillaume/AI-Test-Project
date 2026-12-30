import { expect, test } from '@playwright/test';
import { join } from 'node:path';
import { createVisualProject, login, openProject } from './visual-fixture';

test('从任务发起页选择模型并在协作工作台恢复会话', async ({ page, request }) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  const project = await createVisualProject(request);
  const { organization_id: organizationId } = await (
    await request.get(`/api/v1/projects/${project.id}`, { headers: project.headers })
  ).json();
  const setup = await request.post(`/api/v1/organizations/${organizationId}/models`, {
    headers: project.headers,
    data: { name: '验收协调模型', provider: 'test_double', model_id: 'browser-test-supervisor', routing_tags: ['fast_chat'], is_default: true },
  });
  expect(setup.ok()).toBeTruthy();

  await page.setViewportSize({ width: 1440, height: 900 });
  await login(page);
  await openProject(page, project.id);
  await page.goto('/workspace/ai/new');
  await page.getByRole('button', { name: /设\s*置/ }).click();
  await page.getByText('仅问答', { exact: true }).click();
  await page.getByRole('combobox', { name: '协调模型', exact: true }).click();
  await page.getByText('验收协调模型 · browser-test-supervisor', { exact: true }).click();
  const composer = page.getByLabel('向 SuperAgent 提问或描述测试任务');
  await composer.click();
  await composer.fill('请解释测试点和用例的区别');
  const screenshotDirectory = process.env.E2E_SCREENSHOT_DIR;
  if (screenshotDirectory) await page.screenshot({ path: join(screenshotDirectory, 'composer-model-selection.png') });
  // Chromium 可能在页面消费流后释放响应体。只转发一次真实请求，保留完整事件用于断言。
  let events = '';
  await page.route('**/messages/stream', async route => {
    const upstream = await route.fetch({ maxRetries: 0, maxRedirects: 0 });
    events = await upstream.text();
    await route.fulfill({ response: upstream });
  }, { times: 1 });
  const stream = page.waitForResponse((res) => res.url().endsWith('/messages/stream') && res.request().method() === 'POST');
  await page.getByRole('button', { name: '发送' }).click();
  const response = await stream;
  expect(response.status()).toBe(200);
  const selection = response.request().postDataJSON();
  expect(selection).toMatchObject({ mode: 'direct', role_model_ids: { supervisor: (await setup.json()).id } });
  const result = events.split('\n\n').find((block) => block.includes('event: done'));
  const data = result?.split('\n').find((line) => line.startsWith('data:'));
  expect(JSON.parse(data!.slice(5)).model.model_id).toBe('browser-test-supervisor');
  await expect(page.getByText('[test_double] 当前会话模型响应', { exact: true })).toBeVisible();

  // 首页仅问答不会创建任务。使用页面实际选择的模型另建工作台任务，验证原任务接口和刷新恢复。
  const created = await request.post(`/api/v1/projects/${project.id}/superagent/tasks`, {
    headers: project.headers,
    data: { mode: selection.mode, goal: '解释可验证的预期结果', role_model_ids: selection.role_model_ids },
  });
  expect(created.status()).toBe(201);
  const task = await created.json();
  expect(task.supervisor_reply.model.model_id).toBe('browser-test-supervisor');
  await page.goto(`/workspace/ai/workbench/${task.task.id}`);
  await expect(page).toHaveURL(/\/workspace\/ai\/workbench\/\d+$/);
  await expect(page.getByText('[test_double] 当前会话模型响应', { exact: true })).toBeVisible();
  await page.getByRole('textbox', { name: '向 Supervisor 提问或补充上下文' }).fill('如何编写可验证的预期结果？');
  await page.getByRole('button', { name: '发送' }).click();
  await expect(page.getByText('[test_double] 当前会话模型响应', { exact: true })).toHaveCount(2);
  await page.reload();
  await expect(page.getByText('[test_double] 当前会话模型响应', { exact: true })).toHaveCount(2);

  for (const width of [1024, 1440, 1920, 2560]) {
    await page.setViewportSize({ width, height: 900 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    if (screenshotDirectory && (width === 1024 || width === 1440)) {
      await page.screenshot({ path: join(screenshotDirectory, `supervisor-conversation-${width}.png`) });
    }
  }
  expect(errors).toEqual([]);
});

test('编辑用例草稿并仅提交选定的一个条目', async ({ page, request }) => {
  const project = await createVisualProject(request);
  const tasks = `/api/v1/projects/${project.id}/superagent/tasks`;
  const created = await request.post(tasks, {
    headers: project.headers,
    data: {
      goal: '测试用例草稿编辑和入库验收',
      nodes: [{ node_key: 'case_draft', title: '用例草稿', role_template: 'case_designer' }],
    },
  });
  expect(created.status()).toBe(201);
  const taskId = (await created.json()).task.id;
  await expect.poll(async () => {
    const response = await request.get(`${tasks}/${taskId}`, { headers: project.headers });
    return (await response.json()).task.phase;
  }).toBe('completed');

  await login(page);
  await openProject(page, project.id);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/workspace/ai/workbench/${taskId}`);
  await page.getByRole('tab', { name: /草稿/ }).click();
  const checkboxes = page.getByRole('checkbox', { name: /^选择 / });
  await expect(checkboxes).toHaveCount(4);
  for (const checkbox of (await checkboxes.all()).slice(1)) await checkbox.uncheck();
  await page.locator('.ant-table-row-expand-icon').first().click();
  const action = page.getByPlaceholder('操作步骤（如：调用登录接口）').first();
  await action.fill('访问隔离环境的健康探针');
  await page.getByRole('spinbutton', { name: '预期状态码 1' }).fill('204');
  const screenshotDirectory = process.env.E2E_SCREENSHOT_DIR;
  if (screenshotDirectory) await page.screenshot({ path: join(screenshotDirectory, 'case-artifact-review.png') });
  const saved = page.waitForResponse((response) =>
    response.url().includes('/superagent/artifacts/') && response.request().method() === 'PUT');
  await page.getByRole('button', { name: '保存草稿' }).click();
  expect((await saved).ok()).toBeTruthy();
  const commit = page.waitForResponse((response) => response.url().endsWith('/commit') && response.request().method() === 'POST');
  await page.getByRole('button', { name: '审核入库 (1/4)' }).click();
  const committed = await commit;
  expect(committed.ok()).toBeTruthy();
  const { committed: results } = await committed.json();
  expect(results).toHaveLength(1);
  const business = await request.get(`/api/v1/projects/${project.id}/test-cases/${results[0].id}`, { headers: project.headers });
  expect(await business.json()).toMatchObject({
    steps: [{ action: '访问隔离环境的健康探针' }],
    assertions: [{ type: 'status_code', expected: 204 }],
  });
});
