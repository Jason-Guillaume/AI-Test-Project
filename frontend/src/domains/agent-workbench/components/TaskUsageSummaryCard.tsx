/**
 * SuperAgent 任务 Token 用量卡片：仅展示实际输入、输出与累计 Token 消耗量（无配额与价格概念）。
 */
import { Card, Space, Statistic } from 'antd';
import type { SuperAgentTask, WorkerRun } from '../api/superagentTypes';

interface TaskUsageSummaryCardProps {
  task?: SuperAgentTask | null;
  workers?: WorkerRun[];
  compact?: boolean;
}

function readNum(obj: Record<string, unknown>, ...keys: string[]): number {
  for (const key of keys) {
    const val = obj[key];
    if (typeof val === 'number' && Number.isFinite(val)) return val;
  }
  return 0;
}

export function TaskUsageSummaryCard({ task, workers = [], compact = false }: TaskUsageSummaryCardProps) {
  const taskUsage = (task?.usage_json ?? {}) as Record<string, unknown>;
  const workerIn = workers.reduce((sum, w) => sum + readNum(w.usage_json, 'input_tokens'), 0);
  const workerOut = workers.reduce((sum, w) => sum + readNum(w.usage_json, 'output_tokens'), 0);
  const workerTotal = workers.reduce(
    (sum, w) => sum + (readNum(w.usage_json, 'total_tokens') || (readNum(w.usage_json, 'input_tokens') + readNum(w.usage_json, 'output_tokens'))),
    0,
  );

  const inputTokens = readNum(taskUsage, 'input_tokens') || workerIn;
  const outputTokens = readNum(taskUsage, 'output_tokens') || workerOut;
  const chargedTokens = readNum(taskUsage, 'charged_tokens') + readNum(taskUsage, 'estimated_charged_tokens');
  const usedTokens = chargedTokens || readNum(taskUsage, 'total_tokens') || workerTotal || (inputTokens + outputTokens);

  return (
    <Card size="small" title={compact ? 'Token 用量统计' : undefined}>
      <Space wrap size={compact ? 16 : 24}>
        <Statistic title="累计消耗 Token" value={usedTokens} />
        <Statistic title="输入 Token" value={inputTokens} />
        <Statistic title="输出 Token" value={outputTokens} />
      </Space>
    </Card>
  );
}
