import { expect, test } from '@playwright/test';
import { createVisualProject, login, openProject } from './visual-fixture';

test('真实用例、需求、接口调试、场景编排、数据生成与会话持久化', async ({ page, request }) => {
  const project = await createVisualProject(request);
  const target = await request.post(`/api/v1/projects/${project.id}/targets`, {
    headers: project.headers,
    data: { scheme: 'http', host: '127.0.0.1', port: 8001, allow_active_scan: false, note: '隔离环境健康探针' },
  });
  expect(target.ok()).toBeTruthy();
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));

  await login(page);
  await openProject(page, project.id);
  await page.getByRole('link', { name: '测试用例', exact: true }).click();
  await page.getByRole('button', { name: '新建用例' }).click();
  const dialog = page.getByRole('dialog', { name: '新建测试用例' });
  await dialog.getByRole('button', { name: /确\s*[认定]/ }).click();
  await expect(dialog.getByText('请输入标题')).toBeVisible();
  const caseName = `健康探针鉴权用例 ${Date.now()}`;
  await dialog.getByLabel('用例标题').fill(caseName);
  await dialog.getByRole('button', { name: /确\s*[认定]/ }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText(caseName, { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByText(caseName, { exact: true })).toBeVisible();

  await page.getByRole('link', { name: '需求与测试点', exact: true }).click();
  await page.getByRole('button', { name: '新建需求' }).click();
  const requirement = page.getByRole('dialog', { name: '新建测试需求' });
  await requirement.getByLabel('需求编号').fill('VISUAL-REQ');
  await requirement.getByLabel('名称', { exact: true }).fill('健康探针需求');
  await requirement.getByRole('button', { name: /确\s*[认定]/ }).click();
  await expect(requirement).toBeHidden();
  await page.getByRole('button', { name: '添加测试点' }).click();
  const testPoint = page.getByRole('dialog', { name: '添加测试点' });
  await testPoint.getByLabel('名称', { exact: true }).fill('健康状态码为 200');
  await testPoint.getByRole('button', { name: /确\s*[认定]/ }).click();
  await expect(page.getByText('健康状态码为 200', { exact: true })).toBeVisible();

  await page.getByRole('link', { name: '接口测试', exact: true }).click();
  await expect(page.getByText('验收健康探针')).toBeVisible();
  await expect(page.locator('.monaco-editor').first()).toBeVisible();
  await page.getByLabel('覆盖基础地址').fill('http://127.0.0.1:8001');
  const debug = page.waitForResponse((response) => response.url().endsWith('/debug') && response.request().method() === 'POST');
  await page.getByRole('button', { name: '发送调试' }).click();
  const response = await debug;
  expect(response.ok()).toBeTruthy();
  expect(await response.json()).toMatchObject({ response_status: 200, response_json: { status: 'ok' } });
  await expect(page.getByText('HTTP 200', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: '调试历史' }).click();
  await expect(page.getByRole('dialog').getByText('http://127.0.0.1:8001/healthz')).toBeVisible();
  await page.getByRole('dialog').getByRole('button', { name: /Close|关闭/ }).click();

  await page.getByRole('link', { name: '业务场景', exact: true }).click();
  await page.getByRole('button', { name: '接口节点' }).click();
  await page.getByRole('combobox', { name: '项目接口' }).click();
  await page.getByText('GET · 验收健康探针', { exact: true }).click();
  await page.getByRole('button', { name: '另存为新场景' }).click();
  const scenarioDialog = page.getByRole('dialog', { name: '保存业务场景' });
  await scenarioDialog.getByPlaceholder('场景名称（如：下单支付闭环）').fill('健康探针场景');
  const scenario = page.waitForResponse((result) => result.url().endsWith('/scenarios') && result.request().method() === 'POST');
  await scenarioDialog.getByRole('button', { name: /确\s*[认定]/ }).click();
  const savedScenario = await scenario;
  expect(savedScenario.ok()).toBeTruthy();
  expect(await savedScenario.json()).toMatchObject({ steps: [{ type: 'api', api_definition_id: expect.any(Number) }] });

  await page.getByRole('link', { name: '数据工厂', exact: true }).click();
  await page.getByRole('spinbutton', { name: '生成数量' }).fill('2');
  await page.getByRole('spinbutton', { name: '随机种子' }).fill('123');
  const generate = page.waitForResponse((result) => result.url().endsWith('/data-factory/invoke'));
  await page.getByRole('button', { name: '生成预览' }).click();
  const generated = await generate;
  expect(generated.ok()).toBeTruthy();
  expect(await generated.json()).toMatchObject({ count: 2, seed: 123 });
  await expect(page.getByRole('button', { name: '导出 JSON' })).toBeEnabled();

  await page.getByRole('link', { name: '新建任务', exact: true }).click();
  await page.getByText('快速直接问答 (direct)', { exact: true }).click();
  const question = '健康探针会话持久化检查';
  await page.getByRole('textbox', { name: '任务目标', exact: true }).fill(question);
  await page.getByRole('button', { name: '发起 SuperAgent 任务' }).click();
  await expect(page).toHaveURL(/\/workspace\/ai\/workbench\/\d+$/);
  const session = page.getByText('[test_double] 当前会话模型响应', { exact: true });
  await expect(session).toBeVisible();
  await page.reload();
  await expect(session).toBeVisible();
  expect(errors).toEqual([]);
});
