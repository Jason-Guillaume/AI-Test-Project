/**
 * Mock 服务领域 API：规则列表、创建、启停切换与调用日志查询。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { MockCallLogOut, MockRuleOut, Schemas } from '@/shared/api/types';

export const mockingApi = {
  listRules: (projectId: number) =>
    httpClient.get<MockRuleOut[]>(`/projects/${projectId}/mock-rules`).then((r) => r.data),
  createRule: (projectId: number, body: Schemas['MockRuleCreate']) =>
    httpClient.post<MockRuleOut>(`/projects/${projectId}/mock-rules`, body).then((r) => r.data),
  toggleRule: (projectId: number, ruleId: number) =>
    httpClient.patch<MockRuleOut>(`/projects/${projectId}/mock-rules/${ruleId}/toggle`).then((r) => r.data),
  listLogs: (projectId: number) =>
    httpClient.get<MockCallLogOut[]>(`/projects/${projectId}/mock-logs`).then((r) => r.data),
};
