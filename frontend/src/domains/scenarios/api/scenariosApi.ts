/**
 * 业务场景编排领域 API：场景查询、创建与触发执行。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { BusinessScenarioOut, Schemas } from '@/shared/api/types';

export const scenariosApi = {
  list: (projectId: number) =>
    httpClient.get<BusinessScenarioOut[]>(`/projects/${projectId}/scenarios`).then((r) => r.data),
  create: (projectId: number, body: Schemas['BusinessScenarioCreate']) =>
    httpClient.post<BusinessScenarioOut>(`/projects/${projectId}/scenarios`, body).then((r) => r.data),
  execute: (projectId: number, scenarioId: number) =>
    httpClient.post<Record<string, unknown>>(`/projects/${projectId}/scenarios/${scenarioId}/execute`, {}).then((r) => r.data),
};
