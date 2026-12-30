/** 管理与流水线的真实回归，仅用于本地隔离验收库。 */
import { expect, test } from '@playwright/test';
import { randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, realpathSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createVisualProject, login, openProject } from './visual-fixture';

test('草稿补绑、默认模板执行、最新记录与调度预览相互隔离', async ({ page, request }, info) => {
  const project = await createVisualProject(request);
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'atp-pipeline-')));
  writeFileSync(join(root, 'test_sample.py'), 'def test_sum():\n    assert sum([2, 3]) == 5\n');
  const git = (...args: string[]) => execFileSync('git', args, { cwd: root });
  git('init', '-b', 'main');
  git('add', 'test_sample.py');
  git('-c', 'user.email=qa@example.com', '-c', 'user.name=QA', 'commit', '-m', '验收用例');
  const base = `/api/v1/projects/${project.id}`;
  const registered = await request.post(base + '/local-projects', {
    headers: project.headers, data: { root_path: root, name: '验收仓库' },
  });
  expect(registered.status()).toBe(201);
  await login(page);
  await openProject(page, project.id);
  await page.goto('/workspace/pipelines');
  const button = (name: string | RegExp) => page.getByRole('button', { name }).first();
  const tab = (name: string | RegExp) => page.getByRole('tab', { name }).first();
  await button('新建流水线').click();
  await page.getByLabel('流水线名称').fill('默认模板回归');
  await button(/确\s*定/).click();
  const search = page.getByPlaceholder('搜索名称、仓库地址或分支');
  await search.fill('默认模板');
  await search.press('Enter');
  await expect(page).toHaveURL(/q=/);
  let listCalls = 0;
  page.on('request', req => { if (new URL(req.url()).pathname === base + '/pipelines') listCalls++; });
  await button('默认模板回归').click();
  await button('绑定代码源').click();
  await expect(button('发布版本')).toBeDisabled();
  await page.getByRole('combobox', { name: '待绑定代码源' }).click();
  await page.getByText('本地 · 验收仓库', { exact: true }).click();
  await button('保存绑定').click();
  await expect(button('发布版本')).toBeEnabled();
  await button('发布版本').click();
  await expect(page.getByText('新版本已发布')).toBeVisible();
  await tab('概览').click();
  const triggered = page.waitForResponse(r => r.url().endsWith('/trigger'));
  await button('立即运行').click();
  const run = await (await triggered).json();
  await expect(page.getByText('成功', { exact: true }).first()).toBeVisible({ timeout: 45000 });
  await tab(/运行历史/).click();
  await page.getByPlaceholder(/搜索分支/).fill('nothing-matches');
  await expect(button(/清空筛选/)).toBeVisible();
  await tab('概览').click();
  await expect(page.getByText('Run #' + run.id)).toBeVisible();
  await tab('定时调度').click();
  await button(/预览未来/).click();
  await expect(page.getByText(/#1 本地/)).toContainText('09:00');
  await page.getByPlaceholder('0 9 * * *').fill('0 17 * * *');
  await expect(page.getByText(/#1 本地/)).toHaveCount(0);
  await button(/预览未来/).click();
  await expect(page.getByText(/#1 本地/)).toContainText('17:00');
  await page.screenshot({ path: info.outputPath('schedule.png') });
  await page.reload();
  await expect(tab('定时调度')).toHaveAttribute('aria-selected', 'true');
  expect(listCalls).toBe(0);
  await button('返回清单').click();
  await expect(search).toHaveValue('默认模板');
  await button('默认模板回归').click();
  await tab('编排与代码源').click();
  const editor = page.locator('.monaco-editor').first();
  await expect(editor).toBeVisible();
  await editor.click();
  await page.keyboard.press('ControlOrMeta+End');
  await page.keyboard.type(' ');
  await expect(page.getByText('存在未保存修改')).toBeVisible();
  const confirmation = page.waitForEvent('dialog', { timeout: 8000 });
  const leaving = button('返回清单').click();
  const dialog = await confirmation;
  expect(dialog.message()).toContain('未保存修改');
  await dialog.dismiss();
  await leaving;
  await expect(page.getByText('存在未保存修改')).toBeVisible();
  page.once('dialog', prompt => prompt.accept());
  await button('返回清单').click();
  await expect(search).toHaveValue('默认模板');
});

test('账号操作确认可取消，提交后刷新保持，手机导航默认关闭', async ({ page, request }, info) => {
  const { headers } = await createVisualProject(request);
  const username = 'audit' + Date.now();
  const created = await request.post('/api/v1/users', {
    headers, data: { username, email: username + '@example.com', password: 'Aa9!' + randomUUID(), is_admin: false },
  });
  expect(created.status()).toBe(201);
  await login(page);
  await page.goto('/admin/users');
  const toggle = page.getByRole('switch', { name: username + ' 的账号启用状态' });
  const role = page.getByRole('switch', { name: username + ' 的管理员权限' });
  await role.click();
  await expect(page.getByText(/该用户将能管理整个平台/)).toBeVisible();
  await page.getByRole('button', { name: /取\s*消/ }).click();
  await expect(role).not.toBeChecked();
  await toggle.click();
  await page.getByRole('button', { name: /取\s*消/ }).click();
  await expect(toggle).toBeChecked();
  await toggle.click();
  await page.getByRole('button', { name: '停用账号' }).click();
  await expect(page.getByText(username + ' 已停用')).toBeVisible();
  await page.reload();
  await expect(toggle).not.toBeChecked();
  await toggle.click();
  await page.getByRole('button', { name: '启用账号' }).click();
  await expect(toggle).toBeChecked();
  for (const width of [390, 768, 1024]) {
    await page.setViewportSize({ width, height: 844 });
    for (const path of ['/admin/users', '/admin/projects', '/workspace/settings', '/workspace/pipelines']) {
      await page.goto(path);
      await expect(page.locator('.atp-page-header')).toBeVisible();
      await page.waitForLoadState('networkidle');
      await page.screenshot({ path: info.outputPath(width + '-' + path.split('/').pop() + '.png') });
      expect.soft(await page.evaluate(() => document.documentElement.scrollWidth), path).toBeLessThanOrEqual(width);
      if (width === 390) {
        await expect(page.getByRole('navigation')).toHaveCount(0);
        await page.getByRole('button', { name: '打开导航' }).click();
        await expect(page.getByRole('navigation')).toBeVisible();
        await page.keyboard.press('Escape');
        await expect(page.getByRole('navigation')).toHaveCount(0);
      }
    }
  }
});

test('第二页项目支持远程选择、刷新定位和归档阻断', async ({ page, request }) => {
  const { id, headers } = await createVisualProject(request);
  const base = '/api/v1/projects';
  const { organization_id, key } = await (await request.get(base + '/' + id, { headers })).json();
  const name = '跨页验收' + key;
  expect((await request.patch(base + '/' + id, { headers, data: { name } })).ok()).toBeTruthy();
  for (let index = 0; index < 100; index++) {
    const result = await request.post(base, {
      headers, data: { name: '分页样本' + index, key: key + 'P' + index, organization_id },
    });
    expect(result.status()).toBe(201);
  }
  const first = await request.get(base + '?page=1&page_size=100', { headers });
  expect((await first.json()).items.some((p: { id: number }) => p.id === id)).toBe(false);
  await login(page);
  const selector = page.getByRole('combobox', { name: '当前项目' });
  await selector.fill(name);
  await page.getByText(name, { exact: true }).last().click();
  await expect(page.getByRole('banner').getByTitle(name, { exact: true })).toBeVisible();
  await expect.poll(() => page.evaluate(() => localStorage.getItem('atp_v2_active_project_id'))).toBe(String(id));
  await page.reload();
  await expect(page.getByRole('banner').getByTitle(name, { exact: true })).toBeVisible();
  await page.goto('/admin/projects/members');
  await expect(page.getByTitle(name + ' (' + key + ')', { exact: true })).toBeVisible();
  await page.getByRole('combobox', { name: '选择治理项目' }).fill(name);
  await expect(page.locator('.ant-select-item-option-content').filter({ hasText: name }).first()).toBeVisible();
  const archive = await request.post(base + '/' + id + '/archive', { headers });
  expect(archive.ok()).toBeTruthy();
  await page.goto('/workspace/pipelines');
  await expect(page.getByText(/当前项目不可用/)).toBeVisible();
  await expect(page.getByRole('button', { name: '新建流水线' })).toHaveCount(0);
  expect((await request.post(base + '/' + id + '/restore', { headers })).ok()).toBeTruthy();
  await page.getByRole('button', { name: '重新加载' }).click();
  await expect(page.getByRole('button', { name: '新建流水线' })).toBeVisible();
});
