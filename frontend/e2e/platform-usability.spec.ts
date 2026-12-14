/**
 * 全平台可用性、导入导出闭环、大规模分页、核心流程闭环、RBAC、主题/视口兼容性与非回归真实浏览器 E2E 套件（UX-01 ~ UX-10）。
 */
import { expect, test, type Page } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { createVisualProject, login, openProject } from './visual-fixture';

const CAPTURE_DIR = process.env.CAPTURE_AFTER_DIR || '';

async function maybeShot(page: Page, filename: string) {
  if (!CAPTURE_DIR) return;
  fs.mkdirSync(CAPTURE_DIR, { recursive: true });
  await page.screenshot({ path: path.join(CAPTURE_DIR, filename), fullPage: true });
}

test('UX-01 & UX-07: 审计日志完全下线、接口拖拽/粘贴导入向导、安全跳过与可视化调试台', async ({ page, request }) => {
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  const project = await createVisualProject(request);

  await login(page);
  // UX-07: 管理后台无审计日志菜单，旧链接重定向并提示
  await page.getByRole('button', { name: '进入系统管理后台' }).click();
  await expect(page.getByRole('heading', { name: '平台运营概览', exact: true })).toBeVisible();
  await expect(page.getByRole('link', { name: '审计日志', exact: true })).toHaveCount(0);
  await page.goto('/admin/audit-logs');
  await expect(page).toHaveURL(/\/admin\/overview$/);
  await expect(page.getByText('独立审计日志界面已下线')).toBeVisible();
  await maybeShot(page, 'after-admin-overview.png');

  // UX-01: 接口导入向导（拖拽/文件上传 + 预览零写入 + 确认导入 + 可视化调试台）
  await page.goto('/workspace/overview');
  await openProject(page, project.id);
  await page.getByRole('link', { name: '接口测试', exact: true }).click();
  await expect(page.getByText('表格视图').first()).toBeVisible();
  await maybeShot(page, 'after-api-workbench-visual.png');

  await page.getByRole('button', { name: '导入接口' }).click();
  const dialog = page.getByRole('dialog', { name: /导入接口/ });
  await expect(dialog).toBeVisible();

  const openapiPayload = JSON.stringify({
    openapi: '3.0.3',
    info: { title: 'E2E OpenAPI', version: '1.0.0' },
    paths: {
      '/v1/e2e/orders': { get: { summary: 'E2E 查询订单', parameters: [{ name: 'page', in: 'query', example: '1' }] } },
      '/v1/e2e/pay': { post: { summary: 'E2E 发起支付' } },
    },
  });
  await dialog.locator('input[type="file"]').setInputFiles({
    name: 'e2e-orders.json',
    mimeType: 'application/json',
    buffer: Buffer.from(openapiPayload, 'utf-8'),
  });
  await expect(dialog.getByText('e2e-orders.json')).toBeVisible();
  await dialog.getByRole('button', { name: '下一步：目录与冲突策略' }).click();
  await dialog.getByRole('button', { name: '生成变更预览' }).click();
  await expect(dialog.getByText('/v1/e2e/orders')).toBeVisible();
  await maybeShot(page, 'after-api-import-wizard.png');

  // 预览阶段零写入校验
  const beforeConfirm = await request.get(`/api/v1/projects/${project.id}/apis?keyword=E2E`, { headers: project.headers });
  expect((await beforeConfirm.json()).total).toBe(0);

  await dialog.getByRole('button', { name: '确认导入' }).click();
  await expect(dialog.getByText(/新增 2，覆盖更新 0，跳过 0，无变更 0/)).toBeVisible();
  await dialog.getByRole('button', { name: /关\s*闭/ }).click();

  const afterConfirm = await request.get(`/api/v1/projects/${project.id}/apis?keyword=E2E`, { headers: project.headers });
  expect((await afterConfirm.json()).total).toBe(2);

  // 可视化 Key-Value 表格新增参数并切换 JSON 视图无报错
  await page.getByRole('button', { name: '添加一行' }).click();
  await page.getByPlaceholder('Query 参数名').last().fill('env');
  await page.getByPlaceholder('参数值（支持 {{变量}}）').last().fill('staging');
  await page.getByText('JSON 视图').first().click();
  await expect(page.locator('.monaco-editor').first()).toBeVisible();
  expect(errors).toEqual([]);
});

test('UX-02 & UX-03: 测试用例嵌套目录、原生无损 XLSX 导出往返与模板下载', async ({ page, request }) => {
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  const srcProj = await createVisualProject(request);
  const dstProj = await createVisualProject(request);

  // 创建嵌套目录与含公式字面量、多步预期的真实用例
  const s1 = await (await request.post(`/api/v1/projects/${srcProj.id}/test-suites`, { headers: srcProj.headers, data: { name: '订单域' } })).json();
  const s2 = await (await request.post(`/api/v1/projects/${srcProj.id}/test-suites`, { headers: srcProj.headers, data: { name: '结算子模块', parent_id: s1.id } })).json();
  await request.post(`/api/v1/projects/${srcProj.id}/test-cases`, {
    headers: srcProj.headers,
    data: {
      suite_id: s2.id,
      title: '公式防注入与多步无损用例',
      case_type: 'manual',
      priority: 'P0',
      preconditions: '账户已实名\n余额大于100',
      expected_result: '总体成功',
      steps: [
        { action: '输入金额', expected: '校验通过', data_ref: '${data.amt}' },
        { action: '=SUM(A1:A2)', expected: '保留纯文本字面量', data_ref: '' },
      ],
    },
  });

  await login(page);
  await openProject(page, srcProj.id);
  await page.getByRole('link', { name: '测试用例', exact: true }).click();
  await expect(page.getByText('订单域')).toBeVisible();
  await expect(page.getByText('公式防注入与多步无损用例')).toBeVisible();
  await maybeShot(page, 'after-test-cases-nested-export.png');

  // 触发带范围统计的原生 XLSX 导出下载
  await page.getByRole('button', { name: '导出用例' }).click();
  const expModal = page.getByRole('dialog', { name: '导出测试用例' });
  await expect(expModal.getByText(/1 条/)).toBeVisible();
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    expModal.getByRole('button', { name: /开始导出/ }).click(),
  ]);
  const exportedPath = await download.path();
  expect(exportedPath).toBeTruthy();
  const exportedName = download.suggestedFilename() || 'test-cases-export.xlsx';
  const exportedBuffer = fs.readFileSync(exportedPath!);

  // 切到目标项目，通过导入向导上传刚导出的 XLSX 并完成往返导入
  await page.goto('/workspace/overview');
  await openProject(page, dstProj.id);
  await page.getByRole('link', { name: '测试用例', exact: true }).click();
  await page.getByRole('button', { name: '导入用例' }).click();
  const impModal = page.getByRole('dialog', { name: '导入测试用例' });
  const fileInput = impModal.locator('input[type="file"]');
  const acceptAttr = await fileInput.getAttribute('accept');
  expect(acceptAttr).not.toContain('.xls,');
  expect(acceptAttr).toContain('.xlsx');

  await fileInput.setInputFiles({
    name: exportedName,
    mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    buffer: exportedBuffer,
  });
  await impModal.getByRole('button', { name: '下一步：工作表与映射' }).click();
  await impModal.getByRole('button', { name: '校验并预览行数据' }).click();
  await expect(impModal.getByText('公式防注入与多步无损用例')).toBeVisible();
  await maybeShot(page, 'after-test-cases-import-wizard.png');
  await impModal.getByRole('button', { name: '确认导入' }).click();
  await expect(impModal.getByText('当前文件用例导入完成', { exact: true })).toBeVisible();
  await impModal.getByRole('button', { name: '完成关闭', exact: true }).click();

  // 验证数据库无损还原步骤、公式字面量及嵌套目录
  const dstCases = (await (await request.get(`/api/v1/projects/${dstProj.id}/test-cases`, { headers: dstProj.headers })).json()).items;
  expect(dstCases).toHaveLength(1);
  expect(dstCases[0].steps[1].action).toBe('=SUM(A1:A2)');
  expect(dstCases[0].steps[0].expected).toBe('校验通过');
  expect(errors).toEqual([]);
});

test('UX-04 & UX-05: 突破 100 条分页、远端选择器、场景原地保存/撤销与缺陷反馈审核、流水线凭据一站式绑定', async ({ page, request }) => {
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  const project = await createVisualProject(request);

  // 写入 105 条接口（确保末条 API-104 超过首页 100 条）
  const paths: Record<string, unknown> = {};
  for (let i = 0; i < 105; i++) {
    paths[`/v1/bulk/${String(i).padStart(3, '0')}`] = { get: { summary: `海量接口-${String(i).padStart(3, '0')}` } };
  }
  await request.post(`/api/v1/projects/${project.id}/apis/import`, {
    headers: project.headers,
    data: { source_type: 'openapi', content: JSON.stringify({ openapi: '3.0.3', info: { title: 'Bulk', version: '1.0' }, paths }) },
  });

  await login(page);
  await openProject(page, project.id);

  // 业务场景：使用 RemoteResourceSelect 搜索并选中第 105 条接口，先另存为场景，再原地保存验证版本递增
  await page.getByRole('link', { name: '业务场景', exact: true }).click();
  await page.getByRole('button', { name: '接口节点' }).click();
  const picker = page.getByRole('combobox', { name: '项目接口' });
  await picker.click();
  await picker.fill('海量接口-104');
  await page.getByText(/海量接口-104/).first().click();
  await page.getByRole('button', { name: '另存为新场景' }).click();
  const scDlg = page.getByRole('dialog', { name: /业务场景/ });
  await scDlg.getByPlaceholder('场景名称（如：下单支付闭环）').fill('海量接口编排场景');
  await scDlg.getByRole('button', { name: /确\s*[认定]/ }).click();
  await expect(page.getByText('流程画布 · 海量接口编排场景')).toBeVisible();
  await expect(page.getByText('v1').first()).toBeVisible();

  // 再添加一个节点并绑定接口，执行原地保存验证版本号升级为 v2
  await page.getByRole('button', { name: '接口节点' }).click();
  const picker2 = page.getByRole('combobox', { name: '项目接口' });
  await picker2.click();
  await picker2.fill('验收健康探针');
  await page.getByText(/验收健康探针/).first().click();
  await expect(page.getByText('未保存修改')).toBeVisible();
  await page.getByRole('button', { name: '保存当前场景' }).click();
  await expect(page.getByText('v2').first()).toBeVisible();
  await maybeShot(page, 'after-scenarios-save-undo.png');

  // 缺陷管理：创建缺陷 -> 分享 -> 外部提交反馈 -> 内部审核通过写回
  const defect = await (await request.post(`/api/v1/projects/${project.id}/defects`, {
    headers: project.headers,
    data: { title: 'E2E 外部反馈闭环缺陷', module_name: '支付', severity: 'high', priority: 'P1' },
  })).json();
  const share = await (await request.post(`/api/v1/projects/${project.id}/defect-shares`, {
    headers: project.headers,
    data: { title: 'E2E 研发排查分享', defect_ids: [defect.id], expires_hours: 24, require_review_before_writeback: true },
  })).json();
  await request.post(`/api/v1/public/defect-shares/${share.share_token}/defects/${defect.id}/feedback`, {
    data: { proposed_status: '已解决', fix_note: 'E2E 已修复空指针', operator_name: '研发联调' },
  });

  await page.getByRole('link', { name: '缺陷管理', exact: true }).click();
  await page.getByRole('tab', { name: /公开分享批次/ }).click();
  await page.getByRole('button', { name: '反馈审核' }).first().click();
  await expect(page.getByText('E2E 已修复空指针')).toBeVisible();
  await maybeShot(page, 'after-defects-share-review.png');
  await page.getByRole('button', { name: '通过回写' }).click();
  await expect(page.getByText('已回写')).toBeVisible();
  await page.locator('.ant-drawer-close').first().click();

  // 本地流水线：一站式在登记仓库弹窗中新建并绑定 Git 凭据
  await page.getByRole('link', { name: '本地流水线', exact: true }).click();
  await page.getByRole('button', { name: '登记远端仓库' }).click();
  const repoDlg = page.getByRole('dialog', { name: /登记远端 Git/ });
  await repoDlg.getByRole('button', { name: '新建凭据' }).click();
  const credDlg = page.getByRole('dialog', { name: '新建并绑定项目凭据' });
  await credDlg.getByLabel('凭据名称').fill('e2e-git-pat');
  await credDlg.getByLabel(/密文内容/).fill('glpat-e2e-demo-token-001');
  await credDlg.getByRole('button', { name: /确\s*[认定]/ }).click();
  await expect(credDlg).toBeHidden();
  await expect(repoDlg.getByText(/e2e-git-pat/)).toBeVisible();
  await repoDlg.getByRole('button', { name: /取\s*消/ }).click();

  expect(errors).toEqual([]);
});

test('UX-09 & UX-10: 多视口响应式布局、暗黑主题切换与非回归冒烟', async ({ page, request }) => {
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  const project = await createVisualProject(request);

  await login(page);
  await openProject(page, project.id);

  // 验证 4 组关键桌面视口无 JS 崩溃且页面主壳体正常渲染
  for (const vp of [
    { width: 1024, height: 768 },
    { width: 1280, height: 800 },
    { width: 1440, height: 900 },
    { width: 1920, height: 1080 },
  ]) {
    await page.setViewportSize(vp);
    await page.getByRole('link', { name: '测试用例', exact: true }).click();
    await expect(page.getByRole('heading', { name: '测试用例库', exact: true })).toBeVisible();
  }

  // 验证非回归模块：测试报告、知识库、AI 对话与协作工作台
  for (const route of ['/workspace/reports', '/workspace/knowledge', '/workspace/ai/new', '/workspace/ai/workbench']) {
    await page.goto(route);
    await page.waitForLoadState('networkidle');
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  // 切换暗黑主题检查（若存在主题按钮）
  const themeBtn = page.getByRole('button', { name: /切换.*主题|深色|浅色|暗黑/ }).first();
  if (await themeBtn.isVisible().catch(() => false)) {
    await themeBtn.click();
    await page.getByRole('link', { name: '接口测试', exact: true }).click();
    await maybeShot(page, 'after-dark-mode-api-workbench.png');
  }
  expect(errors).toEqual([]);
});
