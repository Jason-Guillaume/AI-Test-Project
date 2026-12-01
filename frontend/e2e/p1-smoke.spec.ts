import { expect, test } from '@playwright/test';

const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5180';

test('V2 P1 基础浏览器 E2E：登录、创建组织、创建项目、查看审计并安全退出', async ({ page }) => {
  const suffix = Date.now().toString().slice(-6);
  const orgName = `E2E组织-${suffix}`;
  const orgSlug = `e2e-org-${suffix}`;
  const projName = `E2E项目-${suffix}`;
  const projKey = `E2E${suffix}`;

  // 1. 访问首页应重定向到登录页并登录管理员
  await page.goto(BASE_URL);
  await expect(page).toHaveURL(/\/login/);

  await page.getByPlaceholder('请输入用户名或邮箱').fill('admin');
  await page.getByPlaceholder('请输入密码').fill('AdminPass123!');
  await page.getByRole('button', { name: '登 录' }).click();

  // 2. 进入工作台
  await expect(page).toHaveURL(/\/dashboard/, { timeout: 15000 });
  await expect(page.getByText('可见组织数')).toBeVisible();

  // 3. 组织管理：新建组织并确认落库显示
  await page.getByRole('menuitem', { name: '组织管理' }).click();
  await expect(page).toHaveURL(/\/organizations/);
  await page.getByRole('button', { name: '新建组织' }).click();
  const orgDialog = page.getByRole('dialog', { name: '新建组织' });
  await orgDialog.getByPlaceholder('请输入').first().fill(orgName);
  await orgDialog.getByLabel('组织标识 (Slug)').fill(orgSlug);
  await orgDialog.getByRole('button', { name: '确 认' }).click();
  await expect(page.getByText(orgName)).toBeVisible({ timeout: 10000 });

  // 4. 项目管理：在新建组织下创建项目
  await page.getByRole('menuitem', { name: '项目管理' }).click();
  await expect(page).toHaveURL(/\/projects/);
  await page.getByRole('button', { name: '新建项目' }).click();
  const projDialog = page.getByRole('dialog', { name: '新建项目' });
  await projDialog.getByLabel('所属组织').click();
  await page.getByTitle(`${orgName} (${orgSlug})`).click();
  await projDialog.getByPlaceholder('请输入').first().fill(projName);
  await projDialog.getByLabel('项目标识 (Key)').fill(projKey);
  await projDialog.getByRole('button', { name: '确 认' }).click();
  await expect(page.getByText(projName)).toBeVisible({ timeout: 10000 });

  // 5. 操作审计页面可正常加载
  await page.getByRole('menuitem', { name: '操作审计' }).click();
  await expect(page).toHaveURL(/\/audit-logs/);
  await expect(page.getByText('project.create').first()).toBeVisible({ timeout: 10000 });

  // 6. 退出登录并回到 /login
  await page.locator('.ant-pro-layout-header, header').getByText('平台管理员').first().click();
  await page.getByRole('menuitem', { name: '退出登录' }).click();
  await expect(page).toHaveURL(/\/login/, { timeout: 10000 });
});
