/**
 * Web UI 自动化领域 API：
 * 持久化 UI 自动化资产（CRUD/克隆/归档/恢复/引用/用例关联/执行历史）、
 * 页面对象、加密认证配置、运行态探测与受控 Playwright 执行/取消。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { Paginated, Schemas, TestRunOut, WebAuthProfileOut, WebPageObjectOut } from '@/shared/api/types';

export type WebBrowserStatusOut = Schemas['WebBrowserStatusOut'];
export type WebUiAssetOut = Schemas['WebUiAssetOut'];
export type WebUiAssetCreate = Schemas['WebUiAssetCreate'];
export type WebUiAssetUpdate = Schemas['WebUiAssetUpdate'];
export type WebUiAssetReferencesOut = Schemas['WebUiAssetReferencesOut'];
export type WebUiAssetRunOut = Schemas['WebUiAssetRunOut'];
export type ExecutionLinkOut = Schemas['ExecutionLinkOut'];
export type WebUiAssetBindCaseRequest = Schemas['WebUiAssetBindCaseRequest'];

export const webTestingApi = {
  getRuntimeStatus: (projectId: number) =>
    httpClient.get<WebBrowserStatusOut>(`/projects/${projectId}/web-testing/runtime`).then((r) => r.data),

  listAssets: (
    projectId: number,
    params?: { page?: number; page_size?: number; keyword?: string; include_archived?: boolean; is_archived?: boolean },
  ) =>
    httpClient
      .get<Paginated<WebUiAssetOut>>(`/projects/${projectId}/web-assets`, { params })
      .then((r) => r.data),
  getAsset: (projectId: number, assetId: number) =>
    httpClient.get<WebUiAssetOut>(`/projects/${projectId}/web-assets/${assetId}`).then((r) => r.data),
  createAsset: (projectId: number, body: WebUiAssetCreate) =>
    httpClient.post<WebUiAssetOut>(`/projects/${projectId}/web-assets`, body).then((r) => r.data),
  updateAsset: (projectId: number, assetId: number, body: WebUiAssetUpdate) =>
    httpClient.patch<WebUiAssetOut>(`/projects/${projectId}/web-assets/${assetId}`, body).then((r) => r.data),
  cloneAsset: (projectId: number, assetId: number, body?: { name?: string | null }) =>
    httpClient.post<WebUiAssetOut>(`/projects/${projectId}/web-assets/${assetId}/clone`, body ?? {}).then((r) => r.data),
  archiveAsset: (projectId: number, assetId: number) =>
    httpClient.post<WebUiAssetOut>(`/projects/${projectId}/web-assets/${assetId}/archive`).then((r) => r.data),
  restoreAsset: (projectId: number, assetId: number) =>
    httpClient.post<WebUiAssetOut>(`/projects/${projectId}/web-assets/${assetId}/restore`).then((r) => r.data),
  getAssetReferences: (projectId: number, assetId: number) =>
    httpClient.get<WebUiAssetReferencesOut>(`/projects/${projectId}/web-assets/${assetId}/references`).then((r) => r.data),
  listAssetRuns: (projectId: number, assetId: number, params?: { page?: number; page_size?: number }) =>
    httpClient
      .get<Paginated<WebUiAssetRunOut>>(`/projects/${projectId}/web-assets/${assetId}/runs`, { params })
      .then((r) => r.data),
  listRuns: (projectId: number, params?: { asset_id?: number; page?: number; page_size?: number }) =>
    httpClient
      .get<Paginated<WebUiAssetRunOut>>(`/projects/${projectId}/web-testing/runs`, { params })
      .then((r) => r.data),
  listAssetLinks: (projectId: number, assetId: number) =>
    httpClient.get<ExecutionLinkOut[]>(`/projects/${projectId}/web-assets/${assetId}/links`).then((r) => r.data),
  bindAssetCase: (projectId: number, assetId: number, body: WebUiAssetBindCaseRequest) =>
    httpClient.post<ExecutionLinkOut>(`/projects/${projectId}/web-assets/${assetId}/links`, body).then((r) => r.data),
  unbindAssetCase: (projectId: number, assetId: number, linkId: number) =>
    httpClient.delete<{ deleted: number }>(`/projects/${projectId}/web-assets/${assetId}/links/${linkId}`).then((r) => r.data),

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
