/**
 * Web UI 自动化领域 API：页面对象 CRUD/克隆、加密认证配置、运行态探测与受控步骤执行/取消。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { Schemas, TestRunOut, WebAuthProfileOut, WebPageObjectOut } from '@/shared/api/types';

export type WebBrowserStatusOut = Schemas['WebBrowserStatusOut'];

export const webTestingApi = {
  getRuntimeStatus: (projectId: number) =>
    httpClient.get<WebBrowserStatusOut>(`/projects/${projectId}/web-testing/runtime`).then((r) => r.data),
  listPages: (projectId: number) =>
    httpClient.get<WebPageObjectOut[]>(`/projects/${projectId}/web-pages`).then((r) => r.data),
  createPage: (projectId: number, body: Schemas['WebPageObjectCreate']) =>
    httpClient.post<WebPageObjectOut>(`/projects/${projectId}/web-pages`, body).then((r) => r.data),
  updatePage: (projectId: number, pageId: number, body: Schemas['WebPageObjectUpdate']) =>
    httpClient.patch<WebPageObjectOut>(`/projects/${projectId}/web-pages/${pageId}`, body).then((r) => r.data),
  clonePage: (projectId: number, pageId: number, body?: Schemas['WebPageObjectCloneRequest'] | null) =>
    httpClient.post<WebPageObjectOut>(`/projects/${projectId}/web-pages/${pageId}/clone`, body ?? null).then((r) => r.data),
  deletePage: (projectId: number, pageId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/web-pages/${pageId}`).then(() => undefined),
  listAuthProfiles: (projectId: number) =>
    httpClient.get<WebAuthProfileOut[]>(`/projects/${projectId}/web-auth-profiles`).then((r) => r.data),
  createAuthProfile: (projectId: number, body: Schemas['WebAuthProfileCreate']) =>
    httpClient.post<WebAuthProfileOut>(`/projects/${projectId}/web-auth-profiles`, body).then((r) => r.data),
  updateAuthProfile: (projectId: number, profileId: number, body: Schemas['WebAuthProfileUpdate']) =>
    httpClient.patch<WebAuthProfileOut>(`/projects/${projectId}/web-auth-profiles/${profileId}`, body).then((r) => r.data),
  deleteAuthProfile: (projectId: number, profileId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/web-auth-profiles/${profileId}`).then(() => undefined),
  execute: (projectId: number, body: Schemas['WebExecuteRequest']) =>
    httpClient.post<TestRunOut>(`/projects/${projectId}/web-testing/execute`, body).then((r) => r.data),
  cancelRun: (projectId: number, runId: number) =>
    httpClient.post<Record<string, unknown>>(`/projects/${projectId}/web-testing/runs/${runId}/cancel`).then((r) => r.data),
};
