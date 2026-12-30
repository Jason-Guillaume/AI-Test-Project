/**
 * 知识中心审计缺陷专项 Playwright E2E 验收（KC-01/KC-05/KC-08/KC-11/KC-15）：
 * 1. 管理员真实登录空项目，通过 UI 入口完成首个知识库创建与文档录入（非 API 绕过）。
 * 2. 切换知识库 A -> B 时自动清空批量勾选，绝不误删库 A 文档。
 * 3. 选择「全部知识库」发起摘要回填时强制要求先选择具体知识库。
 * 4. 原文、检索调试、文档切片详情均拦截远程图片，零未授权外部请求。
 */
import { expect, test, type APIRequestContext } from '@playwright/test';
import { login, testPassword } from './visual-fixture';

const ADMIN_USER = process.env.E2E_ADMIN_USER ?? 'admin';

async function createEmptyProject(api: APIRequestContext) {
  const loginResp = await api.post('/api/v1/auth/login', {
    data: { username: ADMIN_USER, password: testPassword() },
  });
  expect(loginResp.ok()).toBeTruthy();
  const { access_token } = await loginResp.json();
  const headers = { Authorization: `Bearer ${access_token}` };
  const suffix = Date.now().toString(36);

  const orgResp = await api.post('/api/v1/organizations', {
    headers,
    data: { name: `审计验收组织-${suffix}`, slug: `kc-audit-${suffix}` },
  });
  expect(orgResp.ok()).toBeTruthy();
  const { id: organization_id } = await orgResp.json();

  const projResp = await api.post('/api/v1/projects', {
    headers,
    data: { name: `审计验收空项目-${suffix}`, key: `KA${suffix.slice(-6).toUpperCase()}`, organization_id },
  });
  expect(projResp.ok()).toBeTruthy();
  const { id: projectId } = await projResp.json();
  return { projectId: Number(projectId), headers };
}

test('管理员真实登录空项目：首库创建、跨库删除防误操作、回填选库与零外部图片请求', async ({ page, request }) => {
  const { projectId, headers } = await createEmptyProject(request);

  // 拦截并记录任意发往 evil.example 的外部图片请求
  const blockedExternalRequests: string[] = [];
  await page.route('**://evil.example/**', async (route) => {
    blockedExternalRequests.push(route.request().url());
    await route.abort();
  });

  await login(page);
  await page.evaluate((pid) => {
    localStorage.setItem('atp_v2_active_project_id', String(pid));
  }, projectId);

  // KC-01 & KC-15：空项目进入知识中心，管理员应看到首库空态引导与新建入口
  await page.goto('/workspace/knowledge');
  await expect(page.getByText('当前项目尚未创建知识库')).toBeVisible({ timeout: 15000 });
  await page.getByRole('button', { name: /新建首个知识库/ }).click();
  await page.getByPlaceholder('例如：订单规则与支付风控规范').fill('审计首库A');
  await page.getByRole('button', { name: '确 定' }).click();
  await expect(page.getByText('知识库「审计首库A」已创建')).toBeVisible({ timeout: 10000 });

  // 通过 UI 录入包含外链图片的文档到库 A
  await page.getByRole('button', { name: /录入文档/ }).click();
  await page.getByPlaceholder('例如：订单状态机与逆向退款业务规范').fill('库A外链安全文档');
  await page.getByPlaceholder('粘贴需求文档、接口规范或测试策略...').fill(
    '# 安全测试\n\n退款风控校验规则。\n\n![追踪图](https://evil.example/a-tracker.png)',
  );
  await page.getByRole('button', { name: '确 定' }).click();
  await expect(page.getByText(/文档已录入/)).toBeVisible({ timeout: 15000 });

  // 再创建一个知识库 B 并录入文档 B
  await page.getByRole('button', { name: /新建知识库/ }).click();
  await page.getByPlaceholder('例如：订单规则与支付风控规范').fill('审计次库B');
  await page.getByRole('button', { name: '确 定' }).click();
  await expect(page.getByText('知识库「审计次库B」已创建')).toBeVisible({ timeout: 10000 });

  await page.getByRole('button', { name: /录入文档/ }).click();
  await page.getByPlaceholder('例如：订单状态机与逆向退款业务规范').fill('库B测试文档');
  await page.getByPlaceholder('粘贴需求文档、接口规范或测试策略...').fill('# 库B内容\n\n仅属于知识库B。');
  await page.getByRole('button', { name: '确 定' }).click();
  await expect(page.getByText(/文档已录入/)).toBeVisible({ timeout: 15000 });

  // KC-08：切换到库 A 的文档管理勾选文档，再切换到库 B，确认批量删除按钮消失（选中已清空）
  await page.getByRole('tab', { name: '文档管理' }).click();
  const baseSelect = page.locator('.ant-select[aria-label="知识库范围"]');
  const selectBase = async (name: string) => {
    await baseSelect.click();
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option').filter({ hasText: name }).first().click();
  };
  await selectBase('审计首库A');
  await expect(page.getByRole('button', { name: '库A外链安全文档' })).toBeVisible({ timeout: 10000 });
  await page.locator('tr.ant-table-row .ant-checkbox-wrapper').first().click();
  await expect(page.getByRole('button', { name: /批量软删 \(1\)/ })).toBeVisible();

  // 切换到库 B 后，旧选中必须清空
  await selectBase('审计次库B');
  await expect(page.getByRole('button', { name: '库B测试文档' })).toBeVisible({ timeout: 10000 });
  await expect(page.getByRole('button', { name: /批量软删/ })).toHaveCount(0);

  // KC-11：打开检索调试与切片抽屉检查外链图片拦截（零请求发出）
  await selectBase('审计首库A');
  const target = page.getByRole('row').filter({ hasText: '库A外链安全文档' });
  await expect(target).toHaveCount(1);
  await target.getByRole('button', { name: '切片', exact: true }).click();
  await expect(page.getByText(/已拦截外链图片自动加载/).first()).toBeVisible({ timeout: 10000 });
  await page.keyboard.press('Escape');

  await page.getByRole('tab', { name: '检索调试' }).click();
  await page.getByLabel('检索查询词').fill('退款风控');
  await page.getByRole('button', { name: /执行检索/ }).click();
  await expect(page.getByText(/已拦截外链图片自动加载/).first()).toBeVisible({ timeout: 10000 });

  // KC-05：切换到全部知识库后点击摘要回填，必须提示先选择具体知识库而非 422 报错
  await selectBase('全部知识库');
  await page.getByRole('button', { name: /摘要回填/ }).click();
  await expect(page.getByText(/请先在上方选择一个目标知识库/)).toBeVisible({ timeout: 10000 });
  await expect(page.getByRole('button', { name: /确认并启动本批回填/ })).toBeDisabled();

  // 验证全程 0 次外部图片请求，且库 A 文档完好存在
  expect(blockedExternalRequests).toEqual([]);
  const docsA = await request.get(`/api/v1/projects/${projectId}/knowledge/documents`, { headers });
  expect(docsA.ok()).toBeTruthy();
  const listA = await docsA.json();
  expect(listA.some((d: { title: string }) => d.title === '库A外链安全文档')).toBeTruthy();
});
