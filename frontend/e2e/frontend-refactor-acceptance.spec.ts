/// <reference lib="dom" />

import { expect, test } from '@playwright/test';
import { createPublicShares, createVisualProject, login, openProject } from './visual-fixture';

const workspace = [
  'overview', 'test-assets', 'test-plans', 'api-testing', 'scenarios', 'web-testing', 'data-factory',
  'mocking', 'security-testing', 'pipelines', 'defects', 'reports', 'knowledge', 'agent-workbench', 'recycle-bin',
];
const admin = [
  'users', 'organizations', 'projects', 'permissions', 'models', 'agents', 'skills',
  'tools', 'mcp', 'settings',
];
const sizes = [{ width: 1280, height: 800 }, { width: 1440, height: 900 }, { width: 1920, height: 1080 }];
const baseline = process.env.E2E_CAPTURE_BASELINE === '1';
const screenshotRoot = process.env.E2E_SCREENSHOT_DIR;
const routeFilter = process.env.E2E_VISUAL_ROUTE;
let projectId: number;

test.beforeAll(async ({ request }) => {
  projectId = (await createVisualProject(request)).id;
});

if (!baseline) {
  workspace.push('execution-records', 'scripts');
  admin.push('overview', 'projects/members', 'projects/environments', 'projects/credentials', 'projects/targets');
}

for (const size of sizes) {
  test(`双空间真实页面 ${size.width}×${size.height}`, async ({ page }, testInfo) => {
    test.setTimeout(240_000);
    await page.setViewportSize(size);
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('response', (response) => {
      if (response.url().includes('/api/') && response.status() >= 500) errors.push(`HTTP ${response.status()} ${response.url()}`);
    });

    const capture = async (name: string) => {
      const path = screenshotRoot ? `${screenshotRoot}/${size.width}x${size.height}/${name}.png` : testInfo.outputPath(`${name}.png`);
      await page.screenshot({ path, animations: 'disabled', fullPage: true });
    };

    await page.goto('/login');
    await expect(page.getByPlaceholder('请输入用户名或邮箱')).toBeVisible();
    await capture('login');
    await login(page);
    await openProject(page, projectId);

    for (const [space, routes] of [['workspace', workspace], ['admin', admin]] as const) {
      for (const route of routes) {
        const target = `/${space}/${route}`;
        if (routeFilter && routeFilter !== target) continue;
        await page.goto(target);
        if (route === 'test-plans') {
          await expect(page).toHaveURL(/\/workspace\/test-cases$/);
          await expect(page.getByText(/测试计划已下线/).first()).toBeVisible();
        } else {
          await expect(page).toHaveURL(new RegExp(`/${space}/${route}$`));
        }
        await expect(page.locator('.atp-page-header')).toBeVisible();
        await page.waitForLoadState('networkidle');
        if (!baseline) {
          const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
          await expect.soft(page.locator('.ant-empty-description').filter({ hasText: /^No data$/i })).toHaveCount(0);
          expect.soft(overflow, `${space}/${route} 的页面横向溢出`).toBeLessThanOrEqual(1);
        }
        await capture(`${space}-${route.replaceAll('/', '-')}`);
      }
    }

    expect(errors).toEqual([]);
  });
}

test('主题持久化、跟随系统、导航折叠和分栏键盘操作', async ({ page }, testInfo) => {
  test.skip(baseline, '改造前没有主题和分栏控件');
  await page.setViewportSize({ width: 1440, height: 900 });
  await login(page);
  await openProject(page, projectId);
  await page.getByRole('button', { name: '收起侧边栏' }).click();
  await expect(page.getByRole('button', { name: '展开侧边栏' })).toBeVisible();
  await page.getByRole('button', { name: '展开侧边栏' }).click();
  await page.getByRole('button', { name: '切换主题' }).click();
  await page.getByRole('menuitem', { name: '深色主题' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await expect(page.getByRole('heading', { name: '项目概览', exact: true })).toBeVisible();
  await page.waitForLoadState('networkidle');
  await page.screenshot({
    path: screenshotRoot ? `${screenshotRoot}/dark-overview.png` : testInfo.outputPath('dark-overview.png'),
    animations: 'disabled', fullPage: true,
  });
  await page.getByRole('button', { name: '切换主题' }).click();
  await page.getByRole('menuitem', { name: '跟随系统' }).click();
  await page.emulateMedia({ colorScheme: 'light' });
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
  await page.emulateMedia({ colorScheme: 'dark' });
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await page.getByRole('link', { name: '接口测试', exact: true }).click();
  const separator = page.getByRole('separator', { name: '调整接口目录宽度' });
  const sizeBefore = await separator.getAttribute('aria-valuenow');
  await separator.focus();
  await separator.press('ArrowRight');
  await expect(separator).not.toHaveAttribute('aria-valuenow', sizeBefore ?? '');
  const notices = page.waitForResponse((response) => new URL(response.url()).pathname === '/api/v1/notifications');
  await page.getByRole('button', { name: '站内通知' }).click();
  expect((await notices).ok()).toBeTruthy();
  await expect(page.locator('.atp-notifications')).toBeVisible();
  await page.getByRole('button', { name: '进入系统管理后台' }).click();
  await expect(page).toHaveURL(/\/admin\/overview$/);
});


test('公开缺陷与报告真实分享截图', async ({ page, request }, testInfo) => {
  const shares = await createPublicShares(request, await createVisualProject(request));
  for (const size of sizes) {
    await page.setViewportSize(size);
    for (const kind of ['defects', 'reports'] as const) {
      await page.goto(`/share/${kind}/${shares[kind]}`);
      await expect(page.getByText(kind === 'defects' ? '归档报告显示验收' : '公开报告查看', { exact: false }).first()).toBeVisible();
      const path = screenshotRoot ? `${screenshotRoot}/${size.width}x${size.height}/share-${kind}.png`
        : testInfo.outputPath(`${size.width}-share-${kind}.png`);
      await page.screenshot({ path, animations: 'disabled', fullPage: true });
    }
  }
});
