/**
 * Mock 服务领域 API：规则列表、创建、启停切换、干跑试跑与调用日志查询。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { MockCallLogOut, MockRuleOut, Schemas } from '@/shared/api/types';

export type MockRuleTestRequest = Schemas['MockRuleTestRequest'];
export type MockRuleTestOut = Schemas['MockRuleTestOut'];

export const mockingApi = {
  listRules: (projectId: number) =>
    httpClient.get<MockRuleOut[]>(`/projects/${projectId}/mock-rules`).then((r) => r.data),
  createRule: (projectId: number, body: Schemas['MockRuleCreate']) =>
    httpClient.post<MockRuleOut>(`/projects/${projectId}/mock-rules`, body).then((r) => r.data),
  updateRule: (projectId: number, ruleId: number, body: Schemas['MockRuleUpdate']) =>
    httpClient.patch<MockRuleOut>(`/projects/${projectId}/mock-rules/${ruleId}`, body).then((r) => r.data),
  deleteRule: (projectId: number, ruleId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/mock-rules/${ruleId}`).then(() => undefined),
  toggleRule: (projectId: number, ruleId: number, enabled: boolean) =>
    httpClient
      .patch<MockRuleOut>(`/projects/${projectId}/mock-rules/${ruleId}/toggle`, null, {
        params: { enabled },
      })
      .then((r) => r.data),
  testRule: (projectId: number, ruleId: number, body: MockRuleTestRequest) =>
    httpClient
      .post<MockRuleTestOut>(`/projects/${projectId}/mock-rules/${ruleId}/test`, body)
      .then((r) => r.data),
  listLogs: (projectId: number) =>
    httpClient.get<MockCallLogOut[]>(`/projects/${projectId}/mock-logs`).then((r) => r.data),
  clearLogs: (projectId: number) =>
    httpClient.delete(`/projects/${projectId}/mock-logs`).then((r) => r.data),
};
