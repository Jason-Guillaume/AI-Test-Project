/**
 * 接口调试草稿快照与按 apiId 内存暂存工具（防切接口静默丢草稿）。
 */
import type { ApiBodyType } from '../components/ApiAuthBodyPanel';
import type { ApiDefinitionOut } from '@/shared/api/types';
import { safeJsonStringify } from '@/shared/lib/formatters';

export interface ApiDraftSnapshot {
  name: string;
  method: string;
  path: string;
  headers: Record<string, string>;
  queryParams: Record<string, string>;
  authConfig: Record<string, unknown>;
  bodyType: ApiBodyType;
  bodyText: string;
}

export function toStringRecord(input: Record<string, unknown> | undefined | null): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(input ?? {})) out[k] = typeof v === 'string' ? v : JSON.stringify(v ?? '');
  return out;
}

export function serializeBodySnapshot(bodyType: ApiBodyType, rawContent: unknown): string {
  if (bodyType === 'none') return '';
  if (typeof rawContent === 'string') return rawContent;
  return safeJsonStringify(rawContent ?? {});
}

export function snapshotFromApiDef(apiDef: ApiDefinitionOut): ApiDraftSnapshot {
  const bodyType = (apiDef.body_type as ApiBodyType) || 'json';
  return {
    name: apiDef.name,
    method: apiDef.method,
    path: apiDef.path,
    headers: toStringRecord(apiDef.headers),
    queryParams: toStringRecord(apiDef.query_params),
    authConfig: apiDef.auth_config ?? {},
    bodyType,
    bodyText: serializeBodySnapshot(bodyType, apiDef.body_content),
  };
}

export function isApiDraftDirty(apiDef: ApiDefinitionOut, draft: ApiDraftSnapshot): boolean {
  const saved = snapshotFromApiDef(apiDef);
  const currentBody = draft.bodyType === 'none' ? '' : draft.bodyText;
  return (
    draft.method !== saved.method ||
    draft.path !== saved.path ||
    draft.name !== saved.name ||
    draft.bodyType !== saved.bodyType ||
    currentBody !== saved.bodyText ||
    JSON.stringify(draft.authConfig) !== JSON.stringify(saved.authConfig) ||
    JSON.stringify(draft.headers) !== JSON.stringify(saved.headers) ||
    JSON.stringify(draft.queryParams) !== JSON.stringify(saved.queryParams)
  );
}
