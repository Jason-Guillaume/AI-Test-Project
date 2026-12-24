/**
 * 缺陷管理领域枚举选项、标签配色与接口证据表单转换工具。
 */
import type { Schemas } from '@/shared/api/types';

export type DefectCategory = Schemas['DefectCreate']['category'];
export type DefectSeverity = Schemas['DefectCreate']['severity'];
export type DefectPriority = Schemas['DefectCreate']['priority'];

export const DEFECT_STATUSES = ['待确认', '已确认', '处理中', '待复测', '已修复', '已关闭', '已拒绝', '重新打开'];

export const DEFECT_CATEGORY_OPTIONS: Array<{ value: DefectCategory; label: string; color: string }> = [
  { value: 'functional', label: '功能', color: 'blue' },
  { value: 'api', label: '接口', color: 'geekblue' },
  { value: 'ui', label: 'UI 界面', color: 'purple' },
  { value: 'security', label: '安全', color: 'red' },
  { value: 'performance', label: '性能', color: 'orange' },
];

export const DEFECT_CATEGORY_LABEL: Record<string, string> = Object.fromEntries(
  DEFECT_CATEGORY_OPTIONS.map((item) => [item.value, item.label]),
);

export const DEFECT_CATEGORY_COLOR: Record<string, string> = Object.fromEntries(
  DEFECT_CATEGORY_OPTIONS.map((item) => [item.value, item.color]),
);

export const DEFECT_SEVERITY_OPTIONS: Array<{ value: DefectSeverity; label: string }> = [
  { value: 'critical', label: '致命' },
  { value: 'high', label: '高' },
  { value: 'medium', label: '中' },
  { value: 'low', label: '低' },
];

export const DEFECT_PRIORITY_OPTIONS: Array<{ value: DefectPriority; label: string }> = [
  { value: 'P0', label: 'P0（紧急）' },
  { value: 'P1', label: 'P1（高）' },
  { value: 'P2', label: 'P2（中）' },
  { value: 'P3', label: 'P3（低）' },
];

export const API_METHOD_OPTIONS = ['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS'].map((m) => ({
  value: m,
  label: m,
}));

export const ZENTAO_REPRO_TEMPLATE = [
  '[前置条件]',
  '1. 登录账号/角色：',
  '2. 测试环境/地址：',
  '',
  '[操作步骤]',
  '1. ',
  '2. ',
  '3. ',
].join('\n');

export interface ApiEvidenceFormFields {
  api_method?: string;
  api_url?: string;
  api_request_headers?: string;
  api_request_body?: string;
  api_response?: string;
}

export function buildApiEvidence(values: ApiEvidenceFormFields): Record<string, unknown> | null {
  const entries = [
    ['method', values.api_method?.trim()],
    ['url', values.api_url?.trim()],
    ['request_headers', values.api_request_headers?.trim()],
    ['request_body', values.api_request_body?.trim()],
    ['response', values.api_response?.trim()],
  ].filter(([, val]) => Boolean(val));
  if (entries.length === 0) return null;
  return Object.fromEntries(entries);
}

const SAFE_IMAGE_MIME_TYPES = new Set(['image/png', 'image/jpeg', 'image/jpg', 'image/webp', 'image/gif']);
const SAFE_IMAGE_EXTENSIONS = new Set(['.png', '.jpg', '.jpeg', '.webp', '.gif']);

/** 判断附件是否为浏览器安全可内联预览的光栅图片（排除 SVG 等主动内容）。 */
export function isPreviewableImage(fileName: string, contentType?: string, isScreenshot?: boolean): boolean {
  const lowerMime = (contentType ?? '').split(';')[0].trim().toLowerCase();
  const dotIdx = fileName.lastIndexOf('.');
  const ext = dotIdx >= 0 ? fileName.slice(dotIdx).toLowerCase() : '';
  if (lowerMime === 'image/svg+xml' || ext === '.svg') return false;
  if (SAFE_IMAGE_MIME_TYPES.has(lowerMime)) return true;
  if (SAFE_IMAGE_EXTENSIONS.has(ext)) return true;
  return Boolean(isScreenshot && (!lowerMime || lowerMime === 'application/octet-stream'));
}

export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}
