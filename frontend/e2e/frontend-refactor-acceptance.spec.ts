import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';

const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5185';
const SCREENSHOT_DIR = path.resolve(process.cwd(), 'e2e/screenshots');

test('全平台前端重构验收：双空间 26 路由、真实后端交互、零异常与真实截图采集', async ({ page }) => {
  fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
  await page.setViewportSize({ width: 1440, height: 900 });

  const pageErrors: string[] = [];
  const serverErrors: string[] = [];

  page.on('pageerror', (err) => pageErrors.push(err.message));
  page.on('response', (res) => {
    if (res.status() >= 500) {
      serverErrors.push(`${res.status()} ${res.url()}`);
    }
  });

  // 1. 未登录自动重定向至登录页并完成真实登录
  await page.goto(BASE_URL);
  await expect(page).toHaveURL(/\/login/);
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, '01-login.png'), fullPage: true });

  await page.getByPlaceholder('请输入用户名或邮箱').fill('admin');
  await page.getByPlaceholder('请输入密码').fill('AdminPass123!');
  await page.getByRole('button', { name: '登 录' }).click();
  await expect(page).toHaveURL(/\/workspace\/overview/, { timeout: 15000 });
  await expect(page.getByText('可见组织数')).toBeVisible({ timeout: 15000 });
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, '02-workspace-overview.png'), fullPage: true });

  // 2. 逐一验收普通项目工作台全部 16 个路由
  const workspaceRoutes: Array<{ path: string; keyword: string; shot?: string }> = [
    { path: '/workspace/overview', keyword: '项目概览' },
    { path: '/workspace/projects', keyword: '新建项目' },
    { path: '/workspace/test-assets', keyword: '测试资产', shot: '03-test-assets.png' },
    { path: '/workspace/test-plans', keyword: '测试套件与计划' },
    { path: '/workspace/api-testing', keyword: '接口测试', shot: '04-api-testing.png' },
    { path: '/workspace/scenarios', keyword: '业务场景编排', shot: '05-scenarios-flow.png' },
    { path: '/workspace/web-testing', keyword: 'UI 自动化' },
    { path: '/workspace/data-factory', keyword: '数据工厂' },
    { path: '/workspace/mocking', keyword: 'Mock 服务' },
    { path: '/workspace/security-testing', keyword: '安全测试' },
    { path: '/workspace/pipelines', keyword: '本地流水线', shot: '06-local-pipelines.png' },
    { path: '/workspace/defects', keyword: '缺陷管理' },
    { path: '/workspace/reports', keyword: '报告中心' },
    { path: '/workspace/knowledge', keyword: '知识库' },
    { path: '/workspace/agent-workbench', keyword: 'Agent 工作台', shot: '07-agent-workbench.png' },
    { path: '/workspace/recycle-bin', keyword: '回收站' },
  ];

  for (const route of workspaceRoutes) {
    await page.goto(`${BASE_URL}${route.path}`);
    await expect(page).toHaveURL(new RegExp(route.path.replace(/\//g, '\\/')));
    await expect(page.getByText(route.keyword).first()).toBeVisible({ timeout: 15000 });
    if (route.shot) {
      await page.waitForTimeout(400);
      await page.screenshot({ path: path.join(SCREENSHOT_DIR, route.shot), fullPage: true });
    }
  }

  // 验证本地流水线页面无 Jenkins / Dagu / 云效 外部 CI 文案
  await page.goto(`${BASE_URL}/workspace/pipelines`);
  await expect(page.getByText('本地流水线').first()).toBeVisible();
  const pipelineBody = await page.locator('body').innerText();
  expect(pipelineBody).not.toMatch(/Jenkins|Dagu|云效/i);

  // 3. 验收业务交互：测试资产新建弹窗 + 关闭
  await page.goto(`${BASE_URL}/workspace/test-assets`);
  await page.getByRole('button', { name: /新建用例/ }).click();
  await expect(page.getByText('新建测试用例')).toBeVisible();
  await page.locator('.ant-modal-close').click();

  // 4. 切换进入系统管理后台，逐一验收全部 10 个管理路由
  await page.goto(`${BASE_URL}/admin/users`);
  await expect(page.getByText('系统管理后台').first()).toBeVisible({ timeout: 15000 });

  const adminRoutes: Array<{ path: string; keyword: string; shot?: string }> = [
    { path: '/admin/users', keyword: '用户管理', shot: '08-admin-users.png' },
    { path: '/admin/organizations', keyword: '组织管理' },
    { path: '/admin/permissions', keyword: '权限与令牌' },
    { path: '/admin/models', keyword: '模型管理', shot: '09-admin-models-artex.png' },
    { path: '/admin/agents', keyword: 'Agent 管理' },
    { path: '/admin/skills', keyword: 'Skill 管理' },
    { path: '/admin/tools', keyword: 'Tool 管理' },
    { path: '/admin/mcp', keyword: 'MCP 管理' },
    { path: '/admin/audit-logs', keyword: '审计日志' },
    { path: '/admin/settings', keyword: '系统配置', shot: '10-admin-settings.png' },
  ];

  for (const route of adminRoutes) {
    await page.goto(`${BASE_URL}${route.path}`);
    await expect(page).toHaveURL(new RegExp(route.path.replace(/\//g, '\\/')));
    await expect(page.getByText(route.keyword).first()).toBeVisible({ timeout: 15000 });
    if (route.shot) {
      await page.waitForTimeout(300);
      await page.screenshot({ path: path.join(SCREENSHOT_DIR, route.shot), fullPage: true });
    }
  }

  // 5. 验证 ARTEX 风格卡片/列表双视图切换
  await page.goto(`${BASE_URL}/admin/models`);
  await page.getByText('列表', { exact: true }).click();
  await page.getByText('卡片', { exact: true }).click();

  // 6. 验证响应式平板视口（768x1024）正常渲染无崩溃（侧边栏自动折叠，主内容标题可见）
  await page.setViewportSize({ width: 768, height: 1024 });
  await page.goto(`${BASE_URL}/workspace/overview`);
  await expect(page.getByRole('heading', { name: '项目概览' })).toBeVisible({ timeout: 15000 });

  // 7. 恢复桌面视口并安全退出登录
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByText('平台管理员').first().click();
  await page.getByText('退出登录').click();
  await expect(page).toHaveURL(/\/login/, { timeout: 10000 });

  expect(pageErrors, `发现前端未捕获 JS 异常: ${pageErrors.join('; ')}`).toEqual([]);
  expect(serverErrors, `发现后端 5xx 响应: ${serverErrors.join('; ')}`).toEqual([]);
});
