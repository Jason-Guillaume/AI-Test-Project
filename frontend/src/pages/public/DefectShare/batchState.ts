// 公开缺陷批次分享的纯函数状态工具。
// 本模块不依赖浏览器 DOM 或 React，负责批次搜索、严重程度筛选、本地分页、
// 跨页前后导航、附件元信息格式化与未提交修复草稿判定。
// 与 PublicDefectSharePage、PublicDefectDetail 协作，并供 Node 单元测试直接校验。
// 已知限制：当前基于单次返回的批次摘要做本地过滤和分页；若后端接入服务端分页需另行扩展。

/** 批次清单默认每页条数。单页结果自动隐藏分页器。 */
export const BATCH_PAGE_SIZE = 20;

/** 批次摘要条目最小结构（与 PublicBatchItem 字段对齐）。 */
export interface BatchSummaryItem {
  share_id: string;
  bug_no: string;
  title: string | null;
  severity_label: string | null;
  status: string | null;
}

/** 批次本地分页结果。 */
export interface PaginatedBatchResult<T> {
  page: number;
  pageSize: number;
  total: number;
  totalPages: number;
  startIndex: number;
  items: T[];
}

/** 当前条目在筛选结果中的序号与相邻条目。 */
export interface AdjacentNavigation {
  index: number;
  total: number;
  prevShareId: string | null;
  nextShareId: string | null;
}

/** 单条缺陷尚未提交的修复表单草稿。只保存在前端内存中。 */
export interface RepairDraft {
  description: string;
  version: string;
  commitSha: string;
  name: string;
}

/** 空修复草稿常量，避免不同缺陷共用可变对象。 */
export const EMPTY_REPAIR_DRAFT: RepairDraft = {
  description: '',
  version: '',
  commitSha: '',
  name: '',
};

const SEVERITY_ORDER = ['致命', '紧急', '严重', 'P0', 'P1', '高', '一般', 'P2', '中', '提示', '建议', 'P3', '低'];

/**
 * 按关键词（匹配编号与标题）和严重程度筛选批次条目，保持原批次顺序。
 *
 * @param items 原始批次摘要列表
 * @param keyword 搜索关键词（忽略首尾空白与大小写）
 * @param severity 严重程度标签；为空时不过滤
 */
export function filterBatchItems<T extends BatchSummaryItem>(
  items: readonly T[],
  keyword: string,
  severity: string,
): T[] {
  const normalizedKeyword = keyword.trim().toLowerCase();
  const normalizedSeverity = severity.trim();
  return items.filter((item) => {
    if (normalizedSeverity && (item.severity_label ?? '').trim() !== normalizedSeverity) {
      return false;
    }
    if (!normalizedKeyword) return true;
    const bugNo = (item.bug_no ?? '').toLowerCase();
    const title = (item.title ?? '').toLowerCase();
    return bugNo.includes(normalizedKeyword) || title.includes(normalizedKeyword);
  });
}

/**
 * 提取当前批次中出现过的严重程度选项，按常见严重度从高到低排序。
 * 未知标签保持在已知级别之后并保留首次出现顺序。
 */
export function extractSeverityOptions(items: readonly BatchSummaryItem[]): string[] {
  const seen = new Set<string>();
  const labels: string[] = [];
  for (const item of items) {
    const label = (item.severity_label ?? '').trim();
    if (!label || seen.has(label)) continue;
    seen.add(label);
    labels.push(label);
  }
  return labels.sort((a, b) => {
    const rankA = SEVERITY_ORDER.indexOf(a);
    const rankB = SEVERITY_ORDER.indexOf(b);
    if (rankA !== -1 && rankB !== -1) return rankA - rankB;
    if (rankA !== -1) return -1;
    if (rankB !== -1) return 1;
    return 0;
  });
}

/**
 * 对筛选后的批次结果进行本地分页，自动钳制越界页码到有效范围。
 */
export function paginateBatchItems<T>(
  items: readonly T[],
  page: number,
  pageSize: number = BATCH_PAGE_SIZE,
): PaginatedBatchResult<T> {
  // 兜底非法页大小，避免除以 0 或生成无效切片。
  const safePageSize = Number.isFinite(pageSize) && pageSize >= 1 ? Math.floor(pageSize) : BATCH_PAGE_SIZE;
  const total = items.length;
  const totalPages = Math.max(1, Math.ceil(total / safePageSize));
  const safePage = Number.isFinite(page) ? Math.min(Math.max(1, Math.floor(page)), totalPages) : 1;
  const startIndex = (safePage - 1) * safePageSize;
  return {
    page: safePage,
    pageSize: safePageSize,
    total,
    totalPages,
    startIndex,
    items: items.slice(startIndex, startIndex + safePageSize),
  };
}

/**
 * 计算当前条目在筛选结果中的位置及上一条/下一条 share_id。
 * 手机端前后切换可跨页导航，到首尾边界时返回 null 以禁用按钮。
 */
export function getAdjacentShareIds(
  filtered: readonly BatchSummaryItem[],
  currentShareId: string,
): AdjacentNavigation {
  const index = filtered.findIndex((item) => item.share_id === currentShareId);
  if (index === -1) {
    return { index: -1, total: filtered.length, prevShareId: null, nextShareId: null };
  }
  return {
    index,
    total: filtered.length,
    prevShareId: index > 0 ? filtered[index - 1].share_id : null,
    nextShareId: index < filtered.length - 1 ? filtered[index + 1].share_id : null,
  };
}

/**
 * 计算指定条目在当前筛选列表中的 1-based 页码；找不到时回退到第 1 页。
 */
export function pageForShareId(
  filtered: readonly BatchSummaryItem[],
  shareId: string,
  pageSize: number = BATCH_PAGE_SIZE,
): number {
  const index = filtered.findIndex((item) => item.share_id === shareId);
  if (index === -1) return 1;
  const safePageSize = Number.isFinite(pageSize) && pageSize >= 1 ? Math.floor(pageSize) : BATCH_PAGE_SIZE;
  return Math.floor(index / safePageSize) + 1;
}

/**
 * 判断修复草稿是否包含尚未提交的非空输入。
 * 用于在切换条目时保护未提交内容并避免串入另一条缺陷。
 */
export function isRepairDraftDirty(draft: RepairDraft | null | undefined): boolean {
  if (!draft) return false;
  return Boolean(
    draft.description.trim()
    || draft.version.trim()
    || draft.commitSha.trim()
    || draft.name.trim(),
  );
}

/**
 * 格式化附件大小，便于在预览前直观判断下载成本。
 */
export function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '未知大小';
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

/**
 * 将附件 MIME 类型映射为简短中文标签。
 */
export function attachmentTypeLabel(contentType: string, filename: string): string {
  const normalized = (contentType || '').split(';')[0].trim().toLowerCase();
  if (normalized === 'application/pdf') return 'PDF';
  if (normalized.startsWith('image/')) return '图片';
  if (normalized === 'text/plain') return '文本';
  if (normalized === 'application/json') return 'JSON';
  const ext = filename.includes('.') ? filename.split('.').pop()?.trim().toUpperCase() : '';
  return ext ? ext.slice(0, 8) : '文件';
}

/**
 * 判断附件是否支持在公开页内按需预览。
 */
export function isPreviewableContentType(contentType: string): boolean {
  const normalized = (contentType || '').split(';')[0].trim().toLowerCase();
  return normalized.startsWith('image/') || normalized === 'application/pdf' || normalized === 'text/plain';
}

/**
 * 为默认收起的接口字段或证据生成简洁摘要（行数与字符数）。
 */
export function summarizeBlockText(rawText: string): string {
  if (!rawText) return '空内容';
  const lines = rawText.split(/\r?\n/).length;
  return `${lines} 行 · ${rawText.length} 字符`;
}
