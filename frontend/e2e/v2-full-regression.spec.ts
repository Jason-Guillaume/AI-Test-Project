import { expect, test } from '@playwright/test';

const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5180';

test('V2 P6-P7 全平台菜单与核心闭环真实浏览器 E2E 回归', async ({ page }) => {
  const pageErrors: string[] = [];
  const serverErrors: string[] = [];

  page.on('pageerror', (err) => {
    pageErrors.push(err.message);
  });
  page.on('response', (res) => {
    if (res.status() >= 500) {
      serverErrors.push(`${res.status()} ${res.url()}`);
    }
  });

  // 1. 登录认证
  await page.goto(BASE_URL);
  await expect(page).toHaveURL(/\/login/);
  await page.getByPlaceholder('请输入用户名或邮箱').fill('admin');
  await page.getByPlaceholder('请输入密码').fill('AdminPass123!');
  await page.getByRole('button', { name: '登 录' }).click();
  await expect(page).toHaveURL(/\/dashboard/, { timeout: 15000 });
  await expect(page.getByText('可见组织数')).toBeVisible();

  // 2. 逐一验证全部 14 个 V2 核心业务与系统路由
  const routes: Array<{ path: string; keyword: string }> = [
    { path: '/dashboard', keyword: '可见组织数' },
    { path: '/organizations', keyword: '新建组织' },
    { path: '/projects', keyword: '新建项目' },
    { path: '/api-testing', keyword: '接口' },
    { path: '/test-management', keyword: '测试用例' },
    { path: '/defects', keyword: '缺陷' },
    { path: '/reports', keyword: '报告' },
    { path: '/automation', keyword: '自动化' },
    { path: '/toolbox', keyword: '数据工厂' },
    { path: '/agent-workbench', keyword: 'Agent' },
    { path: '/ai-center', keyword: '模型' },
    { path: '/ai-evaluation', keyword: '评测' },
    { path: '/audit-logs', keyword: '操作审计' },
    { path: '/admin/users', keyword: '用户' },
  ];

  for (const r of routes) {
    await page.goto(`${BASE_URL}${r.path}`);
    await expect(page).toHaveURL(new RegExp(r.path.replace('/', '\\/')));
    await expect(page.getByText(r.keyword).first()).toBeVisible({ timeout: 15000 });
  }

  // 3. 验证刷新页面后认证态与业务数据一致
  await page.goto(`${BASE_URL}/projects`);
  await page.reload();
  await expect(page).toHaveURL(/\/projects/);
  await expect(page.getByText('新建项目')).toBeVisible({ timeout: 10000 });

  // 4. 验证安全退出
  await page.getByText('平台管理员').click();
  await page.getByText('退出登录').click();
  await expect(page).toHaveURL(/\/login/, { timeout: 10000 });

  // 5. 断言全流程零未捕获前端异常与零后端 5xx 错误
  expect(pageErrors, `发现前端未捕获 JS 异常: ${pageErrors.join('; ')}`).toEqual([]);
  expect(serverErrors, `发现后端 5xx 响应: ${serverErrors.join('; ')}`).toEqual([]);
});
