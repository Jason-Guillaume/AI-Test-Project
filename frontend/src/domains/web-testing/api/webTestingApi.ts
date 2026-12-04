/**
 * Web UI 自动化领域 API：页面对象管理、加密认证配置与受控步骤执行。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { Schemas, WebAuthProfileOut, WebPageObjectOut } from '@/shared/api/types';

export const webTestingApi = {
  listPages: (projectId: number) =>
    httpClient.get<WebPageObjectOut[]>(`/projects/${projectId}/web-pages`).then((r) => r.data),
  createPage: (projectId: number, body: Schemas['WebPageObjectCreate']) =>
    httpClient.post<WebPageObjectOut>(`/projects/${projectId}/web-pages`, body).then((r) => r.data),
  deletePage: (projectId: number, pageId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/web-pages/${pageId}`).then(() => undefined),
  listAuthProfiles: (projectId: number) =>
    httpClient.get<WebAuthProfileOut[]>(`/projects/${projectId}/web-auth-profiles`).then((r) => r.data),
  createAuthProfile: (projectId: number, body: Schemas['WebAuthProfileCreate']) =>
    httpClient.post<WebAuthProfileOut>(`/projects/${projectId}/web-auth-profiles`, body).then((r) => r.data),
  deleteAuthProfile: (projectId: number, profileId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/web-auth-profiles/${profileId}`).then(() => undefined),
  execute: (projectId: number, body: Schemas['WebExecuteRequest']) =>
    httpClient.post<Record<string, unknown>>(`/projects/${projectId}/web-testing/execute`, body).then((r) => r.data),
};
