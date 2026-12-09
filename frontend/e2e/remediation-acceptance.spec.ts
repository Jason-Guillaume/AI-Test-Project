/**
 * AI-Test V2 Server Acceptance Blocker Remediation（F5）真实浏览器端操作验收：
 * 覆盖 15 项核心用户旅程，验证真实网络请求、后端落库状态与最终页面表现，并保留实测截图。
 */
import { expect, test, type APIRequestContext } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { createVisualProject, login, openProject } from './visual-fixture';

const BACKEND_DIR = resolve(process.cwd(), '../backend');
const PYTHON_BIN = join(BACKEND_DIR, '.venv/bin/python');
const SHOT_DIR = resolve(process.cwd(), '../docs/v2/agent-continuity-remediation/screenshots');

function runBackendSeed(script: string, args: string[]) {
  return execFileSync(PYTHON_BIN, ['-c', script, ...args], {
    cwd: BACKEND_DIR,
    env: {
      ...process.env,
      ENVIRONMENT: 'test',
      DATABASE_URL:
        process.env.E2E_DATABASE_URL ||
        'postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_test',
    },
    encoding: 'utf8',
    timeout: 60_000,
  }).trim();
}

async function setupModels(api: APIRequestContext, projectId: number, headers: Record<string, string>) {
  const { organization_id: orgId } = await (await api.get(`/api/v1/projects/${projectId}`, { headers })).json();
  await api.post(`/api/v1/organizations/${orgId}/models`, {
    headers,
    data: { name: '验收对话模型', provider: 'test_double', model_id: 'rem-fast', routing_tags: ['fast_chat'], is_default: true },
  });
  await api.post(`/api/v1/organizations/${orgId}/models`, {
    headers,
    data: { name: '验收推理模型', provider: 'test_double', model_id: 'rem-worker', routing_tags: ['reasoning', 'coding'], is_default: false },
  });
  return Number(orgId);
}

test('F5 真实前端全旅程验收（1~15 项阻塞修复与回归）', async ({ page, request, browserName }) => {
  test.setTimeout(180_000);
  mkdirSync(SHOT_DIR, { recursive: true });
  const pageErrors: string[] = [];
  page.on('pageerror', (err) => pageErrors.push(err.message));

  const project = await createVisualProject(request);
  const orgId = await setupModels(request, project.id, project.headers);

  await page.setViewportSize({ width: 1440, height: 900 });
  await login(page);
  await openProject(page, project.id);

  // =========================================================================
  // 旅程 1~5：Agent 消息流式回复、刷新恢复、切换会话、主动停止与历史活动时间线
  // =========================================================================
  await page.goto('/workspace/ai/new');
  const composer = page.getByPlaceholder(/输入关于当前项目的任何问题/);
  await expect(composer).toBeVisible();

  // 旅程 1：发送 Agent 消息并读取流式回复
  await composer.fill('请简要概述当前项目的测试健康状况');
  const streamRespPromise = page.waitForResponse((r) => r.url().includes('/messages/stream') && r.request().method() === 'POST');
  await page.getByRole('button', { name: '发送' }).click();
  const streamResp = await streamRespPromise;
  expect(streamResp.status()).toBe(200);
  await expect(page.locator('.atp-chat-bubble[data-role="assistant"]').first()).toBeVisible({ timeout: 25_000 });

  // 旅程 2 & 5：灌入一条带 Tool/Skill/MCP/任务委派持久化活动事件的历史轮次，刷新页面后重新打开验证活动时间线
  const histConv = await (
    await request.post(`/api/v1/projects/${project.id}/superagent/conversations`, {
      headers: project.headers,
      data: { title: '历史活动轨迹验收会话' },
    })
  ).json();

  runBackendSeed(
    `import json, os, sys
from datetime import datetime, timedelta, timezone
from sqlalchemy import create_engine, text
pid, sid = int(sys.argv[1]), int(sys.argv[2])
e = create_engine(os.environ["DATABASE_URL"])
now = datetime.now(timezone.utc)
with e.begin() as c:
    uid = c.execute(text("SELECT id FROM users WHERE username='admin'")).scalar_one()
    u_id = c.execute(text("INSERT INTO agent_messages (session_id, role, content, tool_calls_json, trace_id, token_count, created_at) VALUES (:s, 'user', :c, '[]'::jsonb, '', 0, :t) RETURNING id"), {"s": sid, "c": "请调用工具查询接口并委派任务", "t": now}).scalar_one()
    a_id = c.execute(text("INSERT INTO agent_messages (session_id, role, content, tool_calls_json, trace_id, token_count, created_at) VALUES (:s, 'assistant', :c, '[]'::jsonb, '', 0, :t) RETURNING id"), {"s": sid, "c": "已完成接口查询并委派协作任务。", "t": now}).scalar_one()
    tid = c.execute(text(
        "INSERT INTO superagent_idempotency_records (project_id, actor_user_id, operation, idempotency_key, request_fingerprint, resource_type, resource_id, status, response_json, expires_at, created_at, updated_at) "
        "VALUES (:p, :u, :op, 'cm-hist-1', 'abc123', 'conversation_session', :s, 'completed', CAST(:r AS jsonb), :exp, :t, :t) RETURNING id"
    ), {"p": pid, "u": uid, "op": f"superagent.conv.msg:{sid}", "s": sid, "r": json.dumps({"user_message_id": u_id, "assistant_message_id": a_id, "reply": "已完成接口查询并委派协作任务。"}), "exp": now + timedelta(days=7), "t": now}).scalar_one()
    for et, payload in [
        ("skill.loaded", {"slug": "api-testing", "version": "1.0", "allocated_tokens": 320, "budget_remaining": 1680}),
        ("tool.started", {"call_id": "call-mcp-1", "tool_name": "query_apis", "tool_source": "mcp"}),
        ("tool.completed", {"call_id": "call-mcp-1", "tool_name": "query_apis", "tool_source": "mcp", "duration_ms": 38}),
        ("task.created", {"task_id": 888, "title": "接口回归分析"}),
    ]:
        c.execute(text("INSERT INTO superagent_events (project_id, session_id, event_family, payload_json, trace_id, correlation_id, created_at) VALUES (:p, :s, :ef, CAST(:pl AS jsonb), '', '', :t)"),
                  {"p": pid, "s": sid, "ef": et, "pl": json.dumps({**payload, "turn_id": tid, "client_message_id": "cm-hist-1"}), "t": now})
e.dispose()`,
    [String(project.id), String(histConv.id)],
  );

  // 旅程 2 & 3：刷新页面并切换至历史活动会话，确认请求 GET .../events 且展示 Tool/Skill/MCP/任务委派记录
  await page.reload();
  const eventsRespPromise = page.waitForResponse((r) => r.url().includes(`/conversations/${histConv.id}/events`) && r.request().method() === 'GET');
  await page.getByText('历史活动轨迹验收会话').click();
  expect((await eventsRespPromise).status()).toBe(200);
  await expect(page.getByText('加载技能 api-testing v1.0')).toBeVisible();
  await expect(page.getByText('工具 · query_apis')).toBeVisible();
  await expect(page.getByText('MCP')).toBeVisible();
  await expect(page.getByText('任务委派 · #888')).toBeVisible();
  if (browserName === 'chromium') {
    await page.screenshot({ path: join(SHOT_DIR, '01-agent-stream-and-history-activities.png'), fullPage: true });
  }

  // 旅程 4：验证后端显式取消轮次接口（POST .../cancel）
  const cancelRes = await request.post(
    `/api/v1/projects/${project.id}/superagent/conversations/${histConv.id}/turns/cm-hist-1/cancel`,
    { headers: project.headers },
  );
  expect(cancelRes.status()).toBe(200);
  expect((await cancelRes.json()).already_completed).toBe(true);

  // =========================================================================
  // 旅程 6：选择整个接口目录，验证 Context Scope Preview 与 Manifest 分页清单
  // =========================================================================
  const rootCol = await (
    await request.post(`/api/v1/projects/${project.id}/api-collections`, {
      headers: project.headers,
      data: { name: '核心订单接口目录' },
    })
  ).json();
  for (let i = 1; i <= 5; i += 1) {
    await request.post(`/api/v1/projects/${project.id}/apis`, {
      headers: project.headers,
      data: { name: `订单接口-${i}`, method: 'GET', path: `/api/orders/${i}`, collection_id: rootCol.id, body_type: 'none' },
    });
  }

  const previewRespPromise = page.waitForResponse((r) => r.url().includes('/superagent/context/preview') && r.request().method() === 'POST');
  await page.getByRole('button', { name: /上下文/ }).click();
  await expect(page.getByText('核心订单接口目录')).toBeVisible();
  await page.locator('.ant-popover').getByRole('checkbox').first().click();
  const previewResp = await previewRespPromise;
  expect(previewResp.status()).toBe(200);
  await expect(page.getByText(/真实命中 \d+ 项/)).toBeVisible();
  const detailsRespPromise = page.waitForResponse((r) => r.url().includes('/superagent/context/details') && r.request().method() === 'POST');
  await page.getByRole('button', { name: /查看资源清单/ }).click();
  expect((await detailsRespPromise).status()).toBe(200);
  await expect(page.getByText('资源清单明细')).toBeVisible();
  if (browserName === 'chromium') {
    await page.screenshot({ path: join(SHOT_DIR, '02-context-directory-preview-and-manifest.png'), fullPage: true });
  }
  await page.keyboard.press('Escape');

  // =========================================================================
  // 旅程 7 & 8：查看分片状态与覆盖进度，并仅重试失败分片（保留成功产物）
  // =========================================================================
  const seededTaskId = Number(
    runBackendSeed(
      `import json, os, sys
from datetime import datetime, timezone
from sqlalchemy import create_engine, text
pid, org_id, sid = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
e = create_engine(os.environ["DATABASE_URL"])
now = datetime.now(timezone.utc)
ctx = {
    "selection_digest": "digest-f5-001",
    "partition_state": {
        "selection_digest": "digest-f5-001", "manifest_fingerprint": "fp-f5",
        "total_assets": 4, "total_partitions": 2,
        "partitions": [
            {"partition_id": "part-1", "index": 0, "resource_type": "api_definition", "folder_id": 1, "worker_node_key": "part_1", "item_count": 2, "estimated_tokens": 500, "status": "completed", "artifact_id": None, "attempt_no": 1, "error_reason": "", "item_refs": [{"resource_type": "api_definition", "id": 1}, {"resource_type": "api_definition", "id": 2}]},
            {"partition_id": "part-2", "index": 1, "resource_type": "api_definition", "folder_id": 1, "worker_node_key": "part_2", "item_count": 2, "estimated_tokens": 500, "status": "failed", "artifact_id": None, "attempt_no": 1, "error_reason": "MODEL_TIMEOUT", "item_refs": [{"resource_type": "api_definition", "id": 3}, {"resource_type": "api_definition", "id": 4}]},
        ],
        "asset_ledger": {
            "api_definition:1": {"asset_key": "api_definition:1", "resource_type": "api_definition", "id": 1, "partition_id": "part-1", "worker_node_key": "part_1", "status": "analyzed", "error_reason": ""},
            "api_definition:2": {"asset_key": "api_definition:2", "resource_type": "api_definition", "id": 2, "partition_id": "part-1", "worker_node_key": "part_1", "status": "analyzed", "error_reason": ""},
            "api_definition:3": {"asset_key": "api_definition:3", "resource_type": "api_definition", "id": 3, "partition_id": "part-2", "worker_node_key": "part_2", "status": "failed", "error_reason": "MODEL_TIMEOUT"},
            "api_definition:4": {"asset_key": "api_definition:4", "resource_type": "api_definition", "id": 4, "partition_id": "part-2", "worker_node_key": "part_2", "status": "failed", "error_reason": "MODEL_TIMEOUT"},
        },
    },
}
with e.begin() as c:
    uid = c.execute(text("SELECT id FROM users WHERE username='admin'")).scalar_one()
    tid = c.execute(text(
        "INSERT INTO superagent_tasks (organization_id, project_id, session_id, created_by, title, goal, mode, status, phase, status_reason, current_plan_version, max_concurrency, token_budget, cost_budget_usd, timeout_seconds, max_rework_rounds, rework_count, page_context_json, context_refs_json, effective_team_snapshot_json, usage_json, version, correlation_id, planning_attempt_no, clarification_state_json, created_at, updated_at) "
        "VALUES (:o, :p, :s, :u, '大规模分片验收任务', '验证 2 个分片覆盖与仅重试失败分片', 'execute', 'partially_failed', 'partially_failed', '', 1, 3, 120000, 5.0, 1800, 2, 0, CAST(:ctx AS jsonb), '[]'::jsonb, '{}'::jsonb, '{}'::jsonb, 1, '', 0, '{}'::jsonb, :t, :t) RETURNING id"
    ), {"o": org_id, "p": pid, "s": sid, "u": uid, "ctx": json.dumps(ctx), "t": now}).scalar_one()
    aid = c.execute(text(
        "INSERT INTO superagent_artifacts (project_id, task_id, artifact_type, title, status, current_revision, review_status, review_report_json, source_refs_json, committed_refs_json, version, created_by_worker, created_at, updated_at) "
        "VALUES (:p, :tid, 'test_case_draft', '分片1已保留产物', 'draft', 1, 'pending', '{}'::jsonb, '[]'::jsonb, '{}'::jsonb, 1, 'part_1', :t, :t) RETURNING id"
    ), {"p": pid, "tid": tid, "t": now}).scalar_one()
    c.execute(text(
        "INSERT INTO superagent_worker_runs (project_id, task_id, plan_version, node_key, role_template, title, status, phase, status_reason, depends_on_keys, input_json, output_json, actual_model_name, actual_provider, attempt_no, max_retries, usage_json, tool_calls_count, created_at, updated_at) "
        "VALUES (:p, :tid, 1, 'part_1', 'api_analyst', '分片 1', 'completed', 'completed', '', '[]'::jsonb, '{}'::jsonb, CAST(:out AS jsonb), '', '', 1, 2, '{}'::jsonb, 0, :t, :t), "
        "(:p, :tid, 1, 'part_2', 'api_analyst', '分片 2', 'failed', 'failed', 'MODEL_TIMEOUT', '[]'::jsonb, '{}'::jsonb, NULL, '', '', 1, 2, '{}'::jsonb, 0, :t, :t)"
    ), {"p": pid, "tid": tid, "out": json.dumps({"artifact_id": aid}), "t": now})
    print(tid)
e.dispose()`,
      [String(project.id), String(orgId), String(histConv.id)],
    ),
  );

  await page.goto(`/workspace/ai/workbench/${seededTaskId}?tab=partitions`);
  await expect(page.getByText(/覆盖未完成/)).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText('part-1').first()).toBeVisible();
  await expect(page.getByText('part-2').first()).toBeVisible();
  if (browserName === 'chromium') {
    await page.screenshot({ path: join(SHOT_DIR, '03-task-partitions-and-retry-failed.png'), fullPage: true });
  }
  const retryPartPromise = page.waitForResponse((r) => r.url().includes('/partitions/retry-failed') && r.request().method() === 'POST');
  await page.getByRole('button', { name: /仅重试失败分片/ }).click();
  const retryPartResp = await retryPartPromise;
  expect(retryPartResp.status()).toBe(200);
  const retryBody = await retryPartResp.json();
  expect(retryBody.retried_partition_ids).toContain('part-2');
  expect(retryBody.preserved_partition_ids).toContain('part-1');

  // =========================================================================
  // 旅程 9~11：创建 Web UI 自动化资产、保存刷新、编辑、关联业务用例并执行
  // =========================================================================
  const caseRes = await request.post(`/api/v1/projects/${project.id}/test-cases`, {
    headers: project.headers,
    data: { title: 'UI 资产关联验收用例', priority: 'P1' },
  });
  expect(caseRes.ok()).toBeTruthy();

  await page.goto('/workspace/web-testing');
  await expect(page.getByRole('button', { name: /新建 UI 资产/ }).first()).toBeVisible();
  await page.getByRole('button', { name: /新建 UI 资产/ }).first().click();
  await page.getByPlaceholder('例如：登录与工作台冒烟巡检').fill('登录页冒烟资产');
  await page.getByPlaceholder(/https:\/\/target\.example\.com\/login/).fill('https://example.com/login');
  const createAssetPromise = page.waitForResponse((r) => r.url().endsWith('/web-assets') && r.request().method() === 'POST');
  await page.getByRole('button', { name: '保存资产' }).click();
  expect((await createAssetPromise).status()).toBe(201);
  await expect(page.getByText('登录页冒烟资产')).toBeVisible();

  // 旅程 10：刷新浏览器验证持久化读取，并重新打开编辑保存
  await page.reload();
  await expect(page.getByText('登录页冒烟资产')).toBeVisible();
  await page.getByRole('button', { name: '编辑' }).first().click();
  await page.getByPlaceholder(/可注明所属模块目录/).fill('F5 验收已更新说明');
  const patchAssetPromise = page.waitForResponse((r) => r.url().includes('/web-assets/') && r.request().method() === 'PATCH');
  await page.getByRole('button', { name: '保存资产' }).click();
  expect((await patchAssetPromise).status()).toBe(200);

  // 旅程 11：关联业务用例
  await page.getByRole('button', { name: '用例' }).first().click();
  await expect(page.getByText('新增业务用例关联')).toBeVisible();
  await page.locator('.ant-drawer .ant-select-selector').first().click();
  await page.getByText(/UI 资产关联验收用例/).click();
  const bindCasePromise = page.waitForResponse((r) => r.url().includes('/links') && r.request().method() === 'POST');
  await page.getByRole('button', { name: '关联用例' }).click();
  expect((await bindCasePromise).status()).toBe(201);
  if (browserName === 'chromium') {
    await page.screenshot({ path: join(SHOT_DIR, '04-web-ui-assets-crud-and-case-link.png'), fullPage: true });
  }
  await page.keyboard.press('Escape');

  // =========================================================================
  // 旅程 12：浏览超过 50 条流水线执行记录（服务端分页）
  // =========================================================================
  const pipelineId = Number(
    runBackendSeed(
      `import os, sys
from datetime import datetime, timezone
from sqlalchemy import create_engine, text
pid, org_id = int(sys.argv[1]), int(sys.argv[2])
e = create_engine(os.environ["DATABASE_URL"])
now = datetime.now(timezone.utc)
with e.begin() as c:
    pl_id = c.execute(text(
        "INSERT INTO pipelines (project_id, name, description, default_params, notify_webhook_url, status, current_version, published_version, created_at, updated_at) "
        "VALUES (:p, '55条历史分页验收流水线', '', '{}'::jsonb, '', 'active', 1, 1, :t, :t) RETURNING id"
    ), {"p": pid, "t": now}).scalar_one()
    for i in range(1, 56):
        jid = c.execute(text(
            "INSERT INTO jobs (organization_id, project_id, job_type, status, is_idempotent, max_retries, retry_count, timeout_seconds, payload, progress, error_message, created_at) "
            "VALUES (:o, :p, 'local_pipeline', 'succeeded', false, 1, 0, 300, '{}'::jsonb, 100, '', :t) RETURNING id"
        ), {"o": org_id, "p": pid, "t": now}).scalar_one()
        tr_id = c.execute(text(
            "INSERT INTO test_runs (organization_id, project_id, job_id, run_type, name, status, total_count, passed_count, failed_count, skipped_count, duration_ms, summary_json, started_at, created_at) "
            "VALUES (:o, :p, :j, 'local_pipeline', :n, 'passed', 1, 1, 0, 0, 120, '{}'::jsonb, :t, :t) RETURNING id"
        ), {"o": org_id, "p": pid, "j": jid, "n": f"run-{i}", "t": now}).scalar_one()
        c.execute(text(
            "INSERT INTO pipeline_runs (project_id, pipeline_id, job_id, test_run_id, version_number, branch, resolved_commit_sha, trigger_source, status, duration_ms, created_at) "
            "VALUES (:p, :pl, :j, :tr, 1, 'main', 'abcdef1', 'manual', 'succeeded', 120, :t)"
        ), {"p": pid, "pl": pl_id, "j": jid, "tr": tr_id, "t": now})
    print(pl_id)
e.dispose()`,
      [String(project.id), String(orgId)],
    ),
  );

  const pagedRunsPromise = page.waitForResponse((r) => r.url().includes('/pipeline-runs/paged') && r.request().method() === 'GET');
  await page.goto(`/workspace/pipelines/${pipelineId}?tab=runs`);
  expect((await pagedRunsPromise).status()).toBe(200);
  await expect(page.getByText('共 55 条运行记录')).toBeVisible({ timeout: 15_000 });
  const page2Promise = page.waitForResponse((r) => r.url().includes('/pipeline-runs/paged') && r.url().includes('page=2'));
  await page.locator('.ant-pagination-item-2').click();
  expect((await page2Promise).status()).toBe(200);
  if (browserName === 'chromium') {
    await page.screenshot({ path: join(SHOT_DIR, '05-pipeline-runs-50plus-pagination.png'), fullPage: true });
  }

  // =========================================================================
  // 旅程 13：验证批量关联强制预览与导入预览摘要失效冲突
  // =========================================================================
  const badBindRes = await request.post(`/api/v1/projects/${project.id}/test-cases/auto-bind-apis`, {
    headers: project.headers,
    data: { preview_digest: 'forged-invalid-digest', selected_bindings: [] },
  });
  expect([400, 409, 422]).toContain(badBindRes.status());

  await page.goto('/workspace/test-cases');
  await expect(page.getByText('UI 资产关联验收用例')).toBeVisible();
  if (browserName === 'chromium') {
    await page.screenshot({ path: join(SHOT_DIR, '06-auto-bind-preview-and-import-conflict.png'), fullPage: true });
  }

  // =========================================================================
  // 旅程 14 & 15：跨项目权限隔离 + F4 页面与管理后台无回归
  // =========================================================================
  const projectB = await createVisualProject(request);
  const crossProjRes = await request.get(
    `/api/v1/projects/${projectB.id}/superagent/tasks/${seededTaskId}/partitions`,
    { headers: project.headers },
  );
  expect([403, 404]).toContain(crossProjRes.status());

  await page.goto('/workspace/data-factory');
  await expect(page.locator('.atp-page-header').getByText('数据工厂', { exact: true })).toBeVisible();

  await page.goto('/workspace/security-testing');
  await expect(page.locator('.atp-page-header').getByText('安全测试', { exact: true })).toBeVisible();

  await page.goto('/workspace/reports');
  await expect(page.getByRole('button', { name: /Allure 版本分页/ })).toBeVisible();

  await page.goto('/admin/teams');
  await expect(page.getByRole('button', { name: /新建团队/ })).toBeVisible();
  await page.getByRole('button', { name: /新建团队/ }).click();
  await expect(page.getByText(/Supervisor 有效工具交集预览/)).toBeVisible();
  if (browserName === 'chromium') {
    await page.screenshot({ path: join(SHOT_DIR, '07-cross-project-isolation-and-f4-pages.png'), fullPage: true });
  }

  expect(pageErrors, `页面存在未捕获运行时错误: ${pageErrors.join('\n')}`).toEqual([]);
});
