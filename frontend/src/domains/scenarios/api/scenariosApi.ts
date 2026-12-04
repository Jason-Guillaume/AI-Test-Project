/**
 * 业务场景编排领域 API：场景查询、创建、原地保存（乐观锁）、软删除、修订历史与按环境触发执行。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { BusinessScenarioOut, Schemas } from '@/shared/api/types';

export const scenariosApi = {
  list: (projectId: number) =>
    httpClient.get<BusinessScenarioOut[]>(`/projects/${projectId}/scenarios`).then((r) => r.data),
  create: (projectId: number, body: Schemas['BusinessScenarioCreate']) =>
    httpClient.post<BusinessScenarioOut>(`/projects/${projectId}/scenarios`, body).then((r) => r.data),
  update: (projectId: number, scenarioId: number, body: Schemas['BusinessScenarioUpdate']) =>
    httpClient.patch<BusinessScenarioOut>(`/projects/${projectId}/scenarios/${scenarioId}`, body).then((r) => r.data),
  remove: (projectId: number, scenarioId: number) =>
    httpClient.delete<{ deleted: number }>(`/projects/${projectId}/scenarios/${scenarioId}`).then((r) => r.data),
  listRevisions: (projectId: number, scenarioId: number) =>
    httpClient
      .get<Schemas['BusinessScenarioRevisionOut'][]>(`/projects/${projectId}/scenarios/${scenarioId}/revisions`)
      .then((r) => r.data),
  execute: (projectId: number, scenarioId: number, environmentId?: number | null) =>
    httpClient
      .post<Record<string, unknown>>(`/projects/${projectId}/scenarios/${scenarioId}/execute`, {
        environment_id: environmentId ?? null,
      })
      .then((r) => r.data),
};
