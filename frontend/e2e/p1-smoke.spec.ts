import { expect, test } from '@playwright/test';
import { createVisualProject, login } from './visual-fixture';

test('管理员概览健康态、审计旧链接重定向、退出和普通用户后台权限校验', async ({ page, request }) => {
  const adminProject = await createVisualProject(request);
  await login(page);
  await page.getByRole('button', { name: '进入系统管理后台' }).click();
  await expect(page.getByRole('heading', { name: '平台运营概览', exact: true })).toBeVisible();
  await expect(page.getByRole('link', { name: '审计日志', exact: true })).toHaveCount(0);
  await page.goto('/admin/audit-logs');
  await expect(page).toHaveURL(/\/admin\/overview$/);
  await expect(page.getByText('独立审计日志界面已下线')).toBeVisible();
  await page.getByRole('button', { name: '用户菜单' }).click();
  await page.getByRole('menuitem', { name: '退出登录' }).click();
  await expect(page).toHaveURL(/\/login$/);

  const suffix = Date.now().toString(36);
  const username = `viewer-${suffix}`;
  const password = `Visual-${suffix}!Aa123`;
  const createViewer = await request.post('/api/v1/users', {
    headers: adminProject.headers,
    data: { username, password, email: `${username}@example.com`, is_admin: false },
  });
  expect(createViewer.ok()).toBeTruthy();
  await page.getByPlaceholder('请输入用户名或邮箱').fill(username);
  await page.getByPlaceholder('请输入密码').fill(password);
  await page.getByRole('button', { name: /登\s*录/ }).click();
  await expect(page.getByText('暂无有权限访问的项目')).toBeVisible();
  await page.goto('/admin/projects');
  await expect(page.getByText('无权访问系统管理后台')).toBeVisible();
});
