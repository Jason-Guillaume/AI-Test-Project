import { expect, type APIRequestContext, type Page } from '@playwright/test';

const username = process.env.E2E_ADMIN_USER ?? 'admin';

export function testPassword() {
  const password = process.env.E2E_ADMIN_PASSWORD;
  if (!password) throw new Error('请为独立验收环境设置 E2E_ADMIN_PASSWORD');
  return password;
}

export async function login(page: Page) {
  await page.goto('/login');
  await page.getByPlaceholder('请输入用户名或邮箱').fill(username);
  await page.getByPlaceholder('请输入密码').fill(testPassword());
  await page.getByRole('button', { name: /登\s*录/ }).click();
  await expect(page).toHaveURL(/\/workspace\/overview$/);
}

export async function createVisualProject(api: APIRequestContext) {
  const loginResponse = await api.post('/api/v1/auth/login', { data: { username, password: testPassword() } });
  expect(loginResponse.ok(), '独立验收环境的管理员登录').toBeTruthy();
  const { access_token } = await loginResponse.json();
  const headers = { Authorization: `Bearer ${access_token}` };
  const suffix = Date.now().toString(36);
  const organization = await api.post('/api/v1/organizations', {
    headers, data: { name: '视觉验收组织', slug: `visual-${suffix}` },
  });
  expect(organization.ok(), '创建视觉验收组织').toBeTruthy();
  const { id: organization_id } = await organization.json();
  const project = await api.post('/api/v1/projects', {
    headers, data: { name: '质量平台验收项目', key: `VIS${suffix.toUpperCase()}`, organization_id },
  });
  expect(project.ok(), '创建视觉验收项目').toBeTruthy();
  const { id } = await project.json();
  const apiDefinition = await api.post(`/api/v1/projects/${id}/apis`, {
    headers, data: { name: '验收健康探针', method: 'GET', path: '/healthz', body_type: 'none' },
  });
  expect(apiDefinition.ok(), '创建调试接口').toBeTruthy();
  return { id: Number(id), headers };
}

export async function openProject(page: Page, id: number) {
  await page.evaluate((projectId) => localStorage.setItem('atp_v2_active_project_id', String(projectId)), id);
  await page.reload();
  await expect(page.locator('.atp-page-header').getByText('项目概览', { exact: true })).toBeVisible();
}

export async function createPublicShares(api: APIRequestContext, project: Awaited<ReturnType<typeof createVisualProject>>) {
  const prefix = `/api/v1/projects/${project.id}`;
  const { headers } = project;
  const defect = await api.post(`${prefix}/defects`, {
    headers, data: { title: '归档报告显示验收', reproduction_steps: '打开报告中心并查看归档报告' },
  });
  expect(defect.ok(), '创建公开分享缺陷').toBeTruthy();
  const defectShare = await api.post(`${prefix}/defect-shares`, {
    headers, data: { title: '测试缺陷分享', defect_ids: [(await defect.json()).id] },
  });
  expect(defectShare.ok(), '创建缺陷分享记录').toBeTruthy();
  const report = await api.post(`${prefix}/reports/import-junit`, {
    headers, multipart: {
      run_name: '界面回归报告',
      file: {
        name: 'results.xml', mimeType: 'application/xml',
        buffer: Buffer.from('<testsuite name="界面回归" tests="1"><testcase classname="reports" name="公开报告查看" time="0.01"/></testsuite>'),
      },
    },
  });
  expect(report.ok(), '导入真实 JUnit 执行记录').toBeTruthy();
  const reportShare = await api.post(`${prefix}/reports/${(await report.json()).report_id}/share`, {
    headers, data: { expires_hours: 1 },
  });
  expect(reportShare.ok(), '创建报告分享记录').toBeTruthy();
  return {
    defects: (await defectShare.json()).share_token as string,
    reports: (await reportShare.json()).share_token as string,
  };
}
