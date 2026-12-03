/**
 * SuperAgent 任务用量与成本分类卡片（收纳于执行监控与诊断面板）：
 * 明确区分已消耗 Token、预留中额度、不确定占用、价目估算成本与权威账单成本，绝不将估算值伪装为真实账单。
 */
import { Card, Space, Statistic, Tag, Typography } from 'antd';
import type { SuperAgentTask, WorkerRun } from '../api/superagentTypes';

interface TaskUsageSummaryCardProps {
  task?: SuperAgentTask | null;
  workers?: WorkerRun[];
  compact?: boolean;
}

const PRICING_LABELS: Record<string, { color: string; label: string }> = {
  known: { color: 'cyan', label: '已定价' },
  free: { color: 'green', label: '免费模型' },
  unknown: { color: 'gold', label: '未配置单价' },
};

function readNum(obj: Record<string, unknown>, ...keys: string[]): number {
  for (const key of keys) {
    const val = obj[key];
    if (typeof val === 'number' && Number.isFinite(val)) return val;
  }
  return 0;
}

function readNullableNum(obj: Record<string, unknown>, key: string): number | null {
  const val = obj[key];
  return typeof val === 'number' && Number.isFinite(val) ? val : null;
}

export function TaskUsageSummaryCard({ task, workers = [], compact = false }: TaskUsageSummaryCardProps) {
  const taskUsage = (task?.usage_json ?? {}) as Record<string, unknown>;
  const workerTokens = workers.reduce(
    (sum, w) => sum + (readNum(w.usage_json, 'total_tokens')
      || (readNum(w.usage_json, 'input_tokens') + readNum(w.usage_json, 'output_tokens'))),
    0,
  );
  const workerEstCost = workers.reduce(
    (sum, w) => sum + readNum(w.usage_json, 'estimated_cost_usd', 'cost_usd'),
    0,
  );

  const chargedTokens = readNum(taskUsage, 'charged_tokens') + readNum(taskUsage, 'estimated_charged_tokens');
  const usedTokens = chargedTokens || readNum(taskUsage, 'total_tokens') || workerTokens;
  const reservedTokens = readNum(taskUsage, 'reserved_tokens');
  const uncertainTokens = readNum(taskUsage, 'uncertain_tokens');
  const estimatedCost = readNum(taskUsage, 'estimated_cost_usd', 'charged_cost_usd', 'cost_usd') || workerEstCost;
  const uncertainCost = readNum(taskUsage, 'uncertain_cost_usd');
  const actualBilled = readNullableNum(taskUsage, 'actual_billed_cost_usd');
  const pricingKey = typeof taskUsage.pricing_status === 'string' ? taskUsage.pricing_status : '';
  const pricingMeta = PRICING_LABELS[pricingKey];

  return (
    <Card
      size="small"
      title={compact ? 'Token 用量与成本明细（估算与账单分离）' : undefined}
      extra={pricingMeta ? <Tag color={pricingMeta.color}>{pricingMeta.label}</Tag> : undefined}
    >
      <Space direction="vertical" size={8} className="atp-full-width">
        <Space wrap size={compact ? 16 : 22}>
          <Statistic title="已消耗 Token" value={usedTokens} />
          <Statistic title="预留中 Token" value={reservedTokens} />
          <Statistic title="不确定占用 Token" value={uncertainTokens} />
          <Statistic title="价目估算成本 ($)" value={estimatedCost.toFixed(4)} />
          <Statistic
            title="权威账单成本"
            value={actualBilled !== null ? `$${actualBilled.toFixed(4)}` : '供应商未提供'}
            valueStyle={{ fontSize: actualBilled !== null ? 20 : 14 }}
          />
        </Space>
        {uncertainTokens > 0 || uncertainCost > 0 ? (
          <Typography.Text type="warning" style={{ fontSize: 12 }}>
            存在未核销的不确定占用：{uncertainTokens.toLocaleString()} tok / 估算 ${uncertainCost.toFixed(4)}（超时或中断请求按保守额度计入预算防超支）。
          </Typography.Text>
        ) : (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            价目估算依据平台模型单价计算；仅当供应商响应返回权威计费字段时显示「权威账单成本」。
          </Typography.Text>
        )}
      </Space>
    </Card>
  );
}
