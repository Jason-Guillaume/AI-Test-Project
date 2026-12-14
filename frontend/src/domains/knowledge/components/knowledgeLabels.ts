/**
 * 知识中心公共文案映射与百分比安全格式化工具。
 */
import type { SummaryGenerationStatus, SummaryReviewStatus } from '@/domains/knowledge/api/knowledgeCenterTypes';

export const CATEGORY_LABELS: Record<string, string> = {
  general: '通用知识',
  requirement: '需求规范',
  business_doc: '业务规则',
  api_doc: '接口契约',
  test_case: '测试用例',
  business_flow: '业务流程',
  defect: '缺陷复盘',
  test_standard: '测试标准',
  tech_doc: '技术文档',
};

export const SUMMARY_STATUS_META: Record<
  SummaryGenerationStatus,
  { label: string; color: string }
> = {
  not_generated: { label: '未生成摘要', color: 'default' },
  queued: { label: '摘要排队中', color: 'processing' },
  running: { label: '摘要生成中', color: 'processing' },
  ready: { label: '摘要就绪', color: 'success' },
  partial: { label: '部分覆盖', color: 'warning' },
  failed: { label: '摘要失败', color: 'error' },
  cancelled: { label: '已取消', color: 'default' },
  stale: { label: '摘要已过期', color: 'warning' },
};

export const REVIEW_STATUS_META: Record<SummaryReviewStatus, { label: string; color: string }> = {
  not_reviewed: { label: '待审核', color: 'default' },
  approved: { label: '已审核通过', color: 'green' },
  rejected: { label: '已驳回', color: 'red' },
};

export const PIPELINE_STATUS_META: Record<string, { label: string; color: string }> = {
  parsed: { label: '解析完成', color: 'green' },
  indexed: { label: '索引完成', color: 'green' },
  ready: { label: '就绪', color: 'green' },
  partial: { label: '部分完成', color: 'orange' },
  pending: { label: '待处理', color: 'blue' },
  parsing: { label: '解析中', color: 'processing' },
  indexing: { label: '索引中', color: 'processing' },
  skipped_unconfigured: { label: '未配置模型', color: 'default' },
  failed: { label: '失败', color: 'red' },
};

export function formatRatioOrNA(ratio: number | null | undefined, denominator: number): string {
  if (denominator <= 0 || ratio === null || ratio === undefined || Number.isNaN(ratio)) {
    return 'N/A';
  }
  return `${Math.round(ratio * 100)}%`;
}

export function formatPageRange(pageStart: number | null | undefined, pageEnd?: number | null): string {
  if (pageStart === null || pageStart === undefined) return '页码不可用';
  if (pageEnd !== null && pageEnd !== undefined && pageEnd !== pageStart) {
    return `第 ${pageStart}–${pageEnd} 页`;
  }
  return `第 ${pageStart} 页`;
}
