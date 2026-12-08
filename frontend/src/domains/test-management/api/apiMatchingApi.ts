/**
 * 测试用例与接口定义安全匹配预览、确认及双向解绑/改绑 API 客户端。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { Schemas } from '@/shared/api/types';

export const apiMatchingApi = {
  previewAutoBindApis: (projectId: number, body: Partial<Schemas['AutoBindApisRequest']>) =>
    httpClient
      .post<Schemas['AutoBindApisPreviewOut']>(`/projects/${projectId}/test-cases/auto-bind-apis/preview`, body)
      .then((r) => r.data),

  confirmAutoBindApis: (projectId: number, body: Partial<Schemas['AutoBindApisRequest']>) =>
    httpClient
      .post<Schemas['AutoBindApisOut']>(`/projects/${projectId}/test-cases/auto-bind-apis`, body)
      .then((r) => r.data),

  getCaseApiLinks: (projectId: number, caseId: number) =>
    httpClient
      .get<Schemas['TestCaseApiLinksOut']>(`/projects/${projectId}/test-cases/${caseId}/api-links`)
      .then((r) => r.data),

  rebindCaseApi: (projectId: number, caseId: number, body: Partial<Schemas['CaseApiRebindRequest']> & { api_definition_id: number }) =>
    httpClient
      .post<Schemas['TestCaseApiLinksOut']>(`/projects/${projectId}/test-cases/${caseId}/api-links/rebind`, body)
      .then((r) => r.data),

  unbindCaseApi: (projectId: number, caseId: number, apiDefinitionId: number) =>
    httpClient
      .delete<Schemas['TestCaseApiLinksOut']>(`/projects/${projectId}/test-cases/${caseId}/api-links/${apiDefinitionId}`)
      .then((r) => r.data),

  getApiLinkedCases: (projectId: number, apiDefinitionId: number) =>
    httpClient
      .get<Schemas['LinkedCaseItemOut'][]>(`/projects/${projectId}/apis/${apiDefinitionId}/linked-cases`)
      .then((r) => r.data),

  unbindApiLinkedCases: (projectId: number, apiDefinitionId: number, body: Schemas['ApiCasesUnbindRequest']) =>
    httpClient
      .post<Schemas['ApiCasesLinkMutationOut']>(`/projects/${projectId}/apis/${apiDefinitionId}/linked-cases/unbind`, body)
      .then((r) => r.data),

  rebindApiLinkedCases: (
    projectId: number,
    apiDefinitionId: number,
    body: Partial<Schemas['ApiCasesRebindRequest']> & { case_ids: number[]; target_api_definition_id: number },
  ) =>
    httpClient
      .post<Schemas['ApiCasesLinkMutationOut']>(`/projects/${projectId}/apis/${apiDefinitionId}/linked-cases/rebind`, body)
      .then((r) => r.data),
};
