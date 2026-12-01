import assert from 'node:assert/strict';
import test from 'node:test';
import fs from 'node:fs';
import path from 'node:path';

test('OpenAPI 契约与前端生成类型文件存在且包含核心 V2 端点', () => {
  const openapiPath = path.resolve(process.cwd(), 'openapi.json');
  const schemaPath = path.resolve(process.cwd(), 'src/api/schema.d.ts');
  assert.ok(fs.existsSync(openapiPath), 'openapi.json 必须存在');
  assert.ok(fs.existsSync(schemaPath), 'src/api/schema.d.ts 必须存在');

  const doc = JSON.parse(fs.readFileSync(openapiPath, 'utf-8'));
  const paths = Object.keys(doc.paths || {});
  assert.ok(paths.includes('/api/v1/auth/login'), '缺少登录契约');
  assert.ok(!paths.includes('/api/v1/auth/register'), '已删除的自助注册接口不得出现在 OpenAPI 中');
  assert.ok(paths.includes('/api/v1/projects/{project_id}/apis'), '缺少接口管理契约');
  assert.ok(paths.includes('/api/v1/projects/{project_id}/agent-sessions/{session_id}/stream'), '缺少 Agent SSE 契约');
  assert.ok(paths.includes('/api/v1/projects/{project_id}/pipelines'), '缺少本地流水线契约');
  assert.ok(!paths.some((p) => p.includes('/ai-eval/')), '严禁存在 AI 评测路由');
});
