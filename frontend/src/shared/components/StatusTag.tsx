/**
 * 全平台语义化状态标签：统一 HTTP 方法、优先级、严重度、审批/执行/缺陷状态色彩。
 */
import { Tag } from 'antd';

const METHOD_COLORS: Record<string, string> = {
  GET: 'blue',
  POST: 'green',
  PUT: 'orange',
  PATCH: 'cyan',
  DELETE: 'red',
  HEAD: 'default',
  OPTIONS: 'purple',
};

const STATUS_MAP: Record<string, { color: string; label: string }> = {
  passed: { color: 'success', label: '通过' },
  success: { color: 'success', label: '成功' },
  succeeded: { color: 'success', label: '成功' },
  approved: { color: 'success', label: '已通过' },
  active: { color: 'success', label: '运行中' },
  enabled: { color: 'success', label: '已启用' },
  closed: { color: 'default', label: '已关闭' },
  failed: { color: 'error', label: '失败' },
  error: { color: 'error', label: '异常' },
  rejected: { color: 'error', label: '已驳回' },
  disabled: { color: 'default', label: '已停用' },
  cancelled: { color: 'default', label: '已取消' },
  running: { color: 'processing', label: '执行中' },
  executing: { color: 'processing', label: '执行中' },
  accepted: { color: 'processing', label: '已受理' },
  reconnecting: { color: 'warning', label: '重连恢复中' },
  uncertain: { color: 'warning', label: '结果不确定' },
  expired: { color: 'default', label: '已过期' },
  pending: { color: 'warning', label: '待处理' },
  published: { color: 'success', label: '已发布' },
  interrupted: { color: 'error', label: '执行中断' },
  draft: { color: 'default', label: '草稿' },
  queued: { color: 'processing', label: '排队中' },
  blocked_by_dependency: { color: 'default', label: '依赖阻塞' },
  review_pending: { color: 'cyan', label: '待复审' },
  open: { color: 'error', label: '待确认' },
  in_progress: { color: 'processing', label: '处理中' },
  fixed: { color: 'cyan', label: '已修复' },
  verified: { color: 'success', label: '已验证' },
  待确认: { color: 'error', label: '待确认' },
  已确认: { color: 'volcano', label: '已确认' },
  处理中: { color: 'processing', label: '处理中' },
  待复测: { color: 'gold', label: '待复测' },
  已修复: { color: 'cyan', label: '已修复' },
  已关闭: { color: 'default', label: '已关闭' },
  已拒绝: { color: 'default', label: '已拒绝' },
  重新打开: { color: 'error', label: '重新打开' },
  planning: { color: 'processing', label: '规划中' },
  ready: { color: 'blue', label: '已就绪' },
  waiting_input: { color: 'warning', label: '等待输入' },
  waiting_approval: { color: 'warning', label: '等待审批' },
  pause_requested: { color: 'gold', label: '暂停请求中' },
  paused: { color: 'default', label: '已暂停' },
  resuming: { color: 'processing', label: '恢复中' },
  completed: { color: 'success', label: '已完成' },
  partially_failed: { color: 'warning', label: '部分失败' },
  timed_out: { color: 'error', label: '已超时' },
  executed: { color: 'success', label: '已执行' },
  reviewed: { color: 'cyan', label: '已复审' },
  needs_rework: { color: 'warning', label: '需返修' },
  partially_committed: { color: 'cyan', label: '部分入库' },
  committed: { color: 'success', label: '已入库' },
  archived: { color: 'default', label: '已归档' },
  critical: { color: 'red', label: '致命' },
  high: { color: 'volcano', label: '高' },
  medium: { color: 'gold', label: '中' },
  low: { color: 'blue', label: '低' },
  P0: { color: 'red', label: 'P0' },
  P1: { color: 'volcano', label: 'P1' },
  P2: { color: 'blue', label: 'P2' },
  P3: { color: 'default', label: 'P3' },
};

export function MethodTag({ method }: { method: string }) {
  const upper = method.toUpperCase();
  return (
    <Tag color={METHOD_COLORS[upper] ?? 'default'} style={{ fontWeight: 600, minWidth: 52, textAlign: 'center' }}>
      {upper}
    </Tag>
  );
}

export function StatusTag({ value, label }: { value: string; label?: string }) {
  const key = value?.trim() || 'unknown';
  const matched = STATUS_MAP[key] ?? STATUS_MAP[key.toLowerCase()];
  return <Tag color={matched?.color ?? 'default'}>{label ?? matched?.label ?? key}</Tag>;
}
