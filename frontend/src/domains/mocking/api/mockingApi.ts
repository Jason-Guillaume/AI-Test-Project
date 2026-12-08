/**
 * Mock 服务领域 API：规则 CRUD/启停/试跑/冲突优先级检查、场景状态管理与服务端分页命中日志。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { MockCallLogOut, MockRuleOut, Schemas } from '@/shared/api/types';

export type MockRuleTestRequest = Schemas['MockRuleTestRequest'];
export type MockRuleTestOut = Schemas['MockRuleTestOut'];
export type MockScenarioStateOut = Schemas['MockScenarioStateOut'];
export type MockLogsPagedOut = Schemas['PaginatedResponse_MockLogOut_'];

export interface MockRuleOverlapItem {
  rule_id: number;
  name: string;
  path_pattern: string;
  priority_rank: number;
  covers_candidate?: boolean;
  candidate_covers_rule?: boolean;
  shadows_candidate?: boolean;
}

export interface MockRulePrecedenceOut {
  rule_id: number;
  name: string;
  method: string;
  path_pattern: string;
  priority_rank: number;
  overlaps_with: MockRuleOverlapItem[];
  shadowed_by_rule_ids: number[];
}

export interface MockRuleOverlapCheckOut {
  has_overlap: boolean;
  is_shadowed: boolean;
  conflicts: MockRuleOverlapItem[];
  shadowed_by: MockRuleOverlapItem[];
}

export interface MockLogsPagedParams {
  page?: number;
  page_size?: number;
  rule_id?: number | null;
  method?: string | null;
  response_status?: number | null;
  path?: string | null;
  start_at?: string | null;
  end_at?: string | null;
}

export const mockingApi = {
  listRules: (projectId: number) =>
    httpClient.get<MockRuleOut[]>(`/projects/${projectId}/mock-rules`).then((r) => r.data),
  getRulePrecedence: (projectId: number) =>
    httpClient.get<MockRulePrecedenceOut[]>(`/projects/${projectId}/mock-rules/precedence`).then((r) => r.data),
  checkOverlap: (projectId: number, body: Schemas['MockRuleOverlapCheckRequest']) =>
    httpClient.post<MockRuleOverlapCheckOut>(`/projects/${projectId}/mock-rules/check-overlap`, body).then((r) => r.data),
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
  listScenarios: (projectId: number) =>
    httpClient.get<MockScenarioStateOut[]>(`/projects/${projectId}/mock-scenarios`).then((r) => r.data),
  resetScenarios: (projectId: number, scenarioName?: string) =>
    httpClient
      .post<Record<string, number>>(`/projects/${projectId}/mock-scenarios/reset`, null, {
        params: scenarioName ? { scenario_name: scenarioName } : undefined,
      })
      .then((r) => r.data),
  listLogs: (projectId: number) =>
    httpClient.get<MockCallLogOut[]>(`/projects/${projectId}/mock-logs`).then((r) => r.data),
  listLogsPaged: (projectId: number, params: MockLogsPagedParams) =>
    httpClient
      .get<MockLogsPagedOut>(`/projects/${projectId}/mock-logs/paged`, { params })
      .then((r) => r.data),
  clearLogs: (projectId: number) =>
    httpClient.delete<Record<string, number>>(`/projects/${projectId}/mock-logs`).then((r) => r.data),
};
