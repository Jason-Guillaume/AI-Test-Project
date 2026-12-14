import { expect, test, type APIRequestContext } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { createVisualProject, login, openProject } from './visual-fixture';

const BACKEND_DIR = resolve(process.cwd(), '../backend');
const PYTHON_BIN = join(BACKEND_DIR, '.venv/bin/python');

function runBackendSeed(script: string, args: string[]) {
  const out = execFileSync(PYTHON_BIN, ['-c', script, ...args], {
    cwd: BACKEND_DIR,
    env: {
      ...process.env,
      ENVIRONMENT: 'test',
      DATABASE_URL: process.env.E2E_DATABASE_URL || 'postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_test',
    },
    encoding: 'utf8',
    timeout: 20_000,
  });
  return out.trim();
}

async function setupModels(api: APIRequestContext, projectId: number, headers: Record<string, string>) {
  const { organization_id: orgId } = await (await api.get(`/api/v1/projects/${projectId}`, { headers })).json();
  const fast = await api.post(`/api/v1/organizations/${orgId}/models`, {
    headers,
    data: { name: '快响应模型', provider: 'test_double', model_id: 'rel-fast', routing_tags: ['fast_chat'], is_default: true },
  });
  expect(fast.ok()).toBeTruthy();
  const worker = await api.post(`/api/v1/organizations/${orgId}/models`, {
    headers,
    data: { name: '执行模型', provider: 'test_double', model_id: 'rel-worker', routing_tags: ['reasoning', 'coding'], is_default: false },
  });
  expect(worker.ok()).toBeTruthy();
}

function parseRgb(color: string): [number, number, number] {
  const m = color.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
  if (!m) throw new Error(`无法解析颜色: ${color}`);
  return [Number(m[1]), Number(m[2]), Number(m[3])];
}

test('V0/V1/V4 长对话游标分页、暗色全局菜单修复、A->B 切页竞态与瞬时 502 草稿保留', async ({ page, request }) => {
  const pageErrors: string[] = [];
  page.on('pageerror', (err) => pageErrors.push(err.message));

  const project = await createVisualProject(request);
  await setupModels(request, project.id, project.headers);
  const shotDir = process.env.E2E_SCREENSHOT_DIR;
  if (shotDir) mkdirSync(shotDir, { recursive: true });

  // 创建会话 A（灌入 260 条历史消息）与会话 B
  const convA = await (await request.post(`/api/v1/projects/${project.id}/superagent/conversations`, {
    headers: project.headers, data: { title: '超长历史回归会话A' },
  })).json();
  const convB = await (await request.post(`/api/v1/projects/${project.id}/superagent/conversations`, {
    headers: project.headers, data: { title: '独立并发会话B' },
  })).json();

  runBackendSeed(
    `import sys
import app.main  # noqa: F401
from app.core.database import SessionLocal
from app.modules.agents.models import AgentMessage
sid = int(sys.argv[1])
with SessionLocal() as db:
    for idx in range(1, 261):
        role = "user" if idx % 2 == 1 else "assistant"
        db.add(AgentMessage(session_id=sid, role=role, content=f"第 {idx} 条历史消息内容"))
    db.commit()`,
    [String(convA.id)],
  );

  await page.setViewportSize({ width: 1440, height: 900 });
  await login(page);
  await openProject(page, project.id);
  await page.goto('/workspace/ai/new');

  // 1. 打开 260 条长会话 A：默认只加载最新 50 条，展示最新消息且存在「加载更早消息」
  await page.getByText('超长历史回归会话A').click();
  await expect(page.getByText('第 260 条历史消息内容')).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText('第 1 条历史消息内容')).toHaveCount(0);
  const loadEarlierBtn = page.getByRole('button', { name: '加载更早消息' });
  await expect(loadEarlierBtn).toBeVisible();
  if (shotDir) await page.screenshot({ path: join(shotDir, 'long-history-light-1440.png') });

  // 点击加载更早消息：检查无重复消息且更早页可见
  await loadEarlierBtn.click();
  await expect(page.getByText('第 205 条历史消息内容')).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText('第 260 条历史消息内容')).toHaveCount(1);

  // 2. 切换深色主题：等待样式稳定并严格校验全局侧栏 Menu 子菜单、顶栏 Select 与文本按钮的真实计算颜色
  await page.getByRole('button', { name: '切换主题' }).click();
  await page.getByRole('menuitem', { name: '深色主题' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await page.waitForTimeout(450);

  const darkColors = await page.evaluate(() => {
    const sub = document.querySelector('.atp-sidebar .ant-menu-sub.ant-menu-inline');
    const sel = document.querySelector('.atp-topbar .ant-select-selector');
    const btn = document.querySelector('.atp-topbar .ant-btn-text');
    return {
      menuSubBg: sub ? getComputedStyle(sub).backgroundColor : '',
      selectBg: sel ? getComputedStyle(sel).backgroundColor : '',
      topbarBtnColor: btn ? getComputedStyle(btn).color : '',
    };
  });
  const [mr, mg, mb] = parseRgb(darkColors.menuSubBg);
  expect(mr).toBeLessThan(60);
  expect(mg).toBeLessThan(60);
  expect(mb).toBeLessThan(60);
  const [sr, sg, sb] = parseRgb(darkColors.selectBg);
  expect(sr).toBeLessThan(60);
  expect(sg).toBeLessThan(60);
  expect(sb).toBeLessThan(60);
  const [tr] = parseRgb(darkColors.topbarBtnColor);
  expect(tr).toBeGreaterThan(180);

  if (shotDir) await page.screenshot({ path: join(shotDir, 'dark-theme-menu-fixed-1440.png') });

  for (const width of [1024, 1440, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width + 2);
    if (width === 1024 && shotDir) await page.screenshot({ path: join(shotDir, 'dark-theme-narrow-1024.png') });
  }
  await page.setViewportSize({ width: 1440, height: 900 });

  // 切回浅色继续交互测试
  await page.getByRole('button', { name: '切换主题' }).click();
  await page.getByRole('menuitem', { name: '浅色主题' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
  await page.waitForTimeout(300);

  // 3. A->B 切页并发竞态：A 延迟流式响应期间立刻切换到 B 并发送消息，B 不受 A 污染
  await page.route(`**/conversations/${convA.id}/messages/stream`, async (route) => {
    // 切换会话会中止原请求，取消后不能对同一条路由调用 continue。
    await page.waitForEvent('requestfailed', { predicate: (req) => req === route.request(), timeout: 10_000 });
  });
  const composer = page.getByLabel('向 SuperAgent 提问或描述测试任务');
  await composer.fill('延迟发往会话A的探测消息');
  const requestA = page.waitForRequest(`**/conversations/${convA.id}/messages/stream`);
  await composer.press('Enter');
  const pendingA = await requestA;
  await page.getByText('独立并发会话B').click();
  await expect(page.locator('.atp-conv-item[data-active="true"]', { hasText: '独立并发会话B' })).toBeVisible();
  await composer.fill('发往会话B的独立消息');
  await composer.press('Enter');
  await expect(page.getByRole('heading', { name: '独立并发会话B' })).toBeVisible({ timeout: 20_000 });
  await expect(page.locator('.atp-chat-bubble[data-role="assistant"]:not([data-streaming="true"])')).toHaveCount(1, { timeout: 20_000 });
  await expect(page.getByText('延迟发往会话A的探测消息')).toHaveCount(0);
  await expect.poll(() => pendingA.failure()?.errorText).toBeTruthy();
  await page.unroute(`**/conversations/${convA.id}/messages/stream`);

  // 4. 瞬时 502 故障：保留当前选中会话与草稿，解除故障后点击重试成功发送
  let failOnce = true;
  await page.route(`**/conversations/${convB.id}/messages/stream`, async (route) => {
    if (failOnce) {
      failOnce = false;
      await route.fulfill({ status: 502, contentType: 'application/json', body: JSON.stringify({ detail: 'upstream temporary 502' }) });
      return;
    }
    await route.continue();
  });
  await expect(page.getByRole('button', { name: '发送' })).toBeVisible();
  await composer.fill('瞬时502保留草稿验证');
  await composer.press('Enter');
  await expect(page.getByRole('button', { name: /重\s*试/ })).toBeVisible({ timeout: 10_000 });
  await expect(composer).toHaveValue('瞬时502保留草稿验证');
  await expect(page.getByRole('heading', { name: '独立并发会话B' })).toBeVisible();
  await page.getByRole('button', { name: /重\s*试/ }).click();
  await expect(page.locator('.atp-chat-bubble[data-role="assistant"]:not([data-streaming="true"])')).toHaveCount(2, { timeout: 20_000 });
  await page.unroute(`**/conversations/${convB.id}/messages/stream`);

  // 5. 键盘快捷键 Alt+A 呼出与收起业务页助手，并确认既有流水线页无回归异常
  await page.goto('/workspace/test-cases');
  await expect(page.getByRole('heading', { name: '测试用例库' })).toBeVisible();
  await page.keyboard.press('Alt+a');
  const panel = page.getByRole('complementary', { name: 'SuperAgent 上下文助手' });
  await expect(panel).toBeVisible();
  await page.keyboard.press('Alt+a');
  await expect(panel).toHaveCount(0);

  await page.goto('/workspace/pipelines');
  await expect(page.locator('.atp-page-header')).toBeVisible();
  expect(pageErrors).toEqual([]);
});

test('V2/V3/V4 不确定审批人工对账界面与估算/权威账单分离展示验收', async ({ page, request }) => {
  const pageErrors: string[] = [];
  page.on('pageerror', (err) => pageErrors.push(err.message));

  const project = await createVisualProject(request);
  await setupModels(request, project.id, project.headers);
  const shotDir = process.env.E2E_SCREENSHOT_DIR;
  if (shotDir) mkdirSync(shotDir, { recursive: true });

  const created = await request.post(`/api/v1/projects/${project.id}/superagent/tasks`, {
    headers: project.headers,
    data: {
      goal: '验证不确定审批对账与成本分类展示',
      mode: 'execute',
      nodes: [{ node_key: 'api_check', title: '契约与风险核查', role_template: 'api_analyst', inputs: { skip_artifact: true } }],
    },
  });
  expect(created.status()).toBe(201);
  const taskId = Number((await created.json()).task.id);
  await expect.poll(async () => {
    const resp = await request.get(`/api/v1/projects/${project.id}/superagent/tasks/${taskId}`, { headers: project.headers });
    return (await resp.json()).task.phase;
  }, { timeout: 30_000 }).toBe('completed');

  // 写入真实持久化不确定结果审批请求与分离成本账本数据
  runBackendSeed(
    `import sys
import app.main  # noqa: F401
from app.core.database import SessionLocal
from app.modules.agents.workspace_models import SuperAgentHumanRequest, SuperAgentTask
tid = int(sys.argv[1])
pid = int(sys.argv[2])
with SessionLocal() as db:
    task = db.get(SuperAgentTask, tid)
    task.usage_json = {
        "charged_tokens": 1840, "provider_tokens": 1840, "estimated_charged_tokens": 0,
        "reserved_tokens": 256, "uncertain_tokens": 320,
        "estimated_cost_usd": 0.0046, "uncertain_cost_usd": 0.0012,
        "actual_billed_cost_usd": None, "pricing_status": "known",
    }
    db.add(SuperAgentHumanRequest(
        project_id=pid, task_id=tid, request_type="risk_approval",
        title="远端发布工具调用结果不确定",
        prompt="调用 mcp_deploy_release 时发生超时中断，无法确认远端变更是否已生效，请核对后决定。",
        impact_summary="目标环境：staging，已拦截自动重试",
        risk_level="high", status="pending", requested_by_worker="api_analyst",
        payload_json={
            "outcome_uncertain": True, "approval_status": "uncertain",
            "tool_name": "mcp_deploy_release", "tool_source": "mcp",
            "args_redacted": {"env": "staging", "release": "v2.4", "token": "***"},
        },
    ))
    db.commit()`,
    [String(taskId), String(project.id)],
  );

  await page.setViewportSize({ width: 1440, height: 900 });
  await login(page);
  await openProject(page, project.id);
  await page.goto(`/workspace/ai/workbench/${taskId}`);

  // 校验中栏不确定审批卡片（展示核对与升级动作，禁止盲目重试）
  await expect(page.getByText('远端发布工具调用结果不确定')).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText('外部副作用可能已经发生，禁止直接重复执行')).toBeVisible();
  await expect(page.getByRole('button', { name: '核对确认已完成' })).toBeVisible();
  await expect(page.getByRole('button', { name: '升级人工处理' })).toBeVisible();

  // 校验右栏执行监控的用量与估算/权威账单分离展示
  await expect(page.getByText('已消耗 Token')).toBeVisible();
  await expect(page.getByText('预留中 Token')).toBeVisible();
  await expect(page.getByText('不确定占用 Token')).toBeVisible();
  await expect(page.getByText('价目估算成本 ($)')).toBeVisible();
  await expect(page.getByText('权威账单成本')).toBeVisible();
  await expect(page.getByText('供应商未提供')).toBeVisible();
  if (shotDir) await page.screenshot({ path: join(shotDir, 'workbench-uncertain-and-usage-light-1440.png') });

  // 切换深色主题截取工作台对照图
  await page.getByRole('button', { name: '切换主题' }).click();
  await page.getByRole('menuitem', { name: '深色主题' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await page.waitForTimeout(450);
  if (shotDir) await page.screenshot({ path: join(shotDir, 'workbench-uncertain-and-usage-dark-1440.png') });

  // 校验待处理事项页（HumanRequestCard）同样正确呈现不确定审批核对按钮
  await page.goto('/workspace/ai/inbox');
  await expect(page.getByText('远端发布工具调用结果不确定')).toBeVisible({ timeout: 15_000 });
  await expect(page.getByRole('button', { name: '核对确认已完成' })).toBeVisible();
  await expect(page.getByRole('button', { name: '升级人工处理' })).toBeVisible();

  expect(pageErrors).toEqual([]);
});
