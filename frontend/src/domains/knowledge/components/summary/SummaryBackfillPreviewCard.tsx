/**
 * 批量知识摘要回填预算预览详情区块。
 */
import { Alert, Descriptions, Tag, Typography } from 'antd';
import type { SummaryJobPreviewOut } from '@/domains/knowledge/api/knowledgeCenterApi';

interface BudgetPlanInfo {
  planned_calls?: number;
  max_calls_with_retries?: number;
  estimated_input_tokens?: number;
  cost_known?: boolean;
  estimated_cost_usd?: number | null;
  limits?: { max_calls?: number };
}

interface Props {
  preview: SummaryJobPreviewOut;
}

export function SummaryBackfillPreviewCard({ preview }: Props) {
  const selectedCount = preview.selected_count ?? preview.document_count;
  const batchSize = preview.batch_size ?? preview.max_batch_documents;
  const totalAuthorized = preview.total_authorized || selectedCount + (preview.truncated_document_count ?? 0);
  const remainingCount = preview.remaining_count ?? Math.max(0, totalAuthorized - selectedCount);
  const budget = preview.budget_plan as BudgetPlanInfo | undefined;
  const estInputTokens = budget?.estimated_input_tokens ?? preview.estimated_input_tokens ?? 0;
  const maxCalls = budget?.limits?.max_calls ?? budget?.max_calls_with_retries ?? budget?.planned_calls;
  const costKnown = budget?.cost_known === true && typeof budget.estimated_cost_usd === 'number';
  const costLabel = costKnown ? `$${budget!.estimated_cost_usd!.toFixed(4)}` : '费用未知';

  return (
    <>
      {remainingCount > 0 && (
        <Alert
          type="warning"
          showIcon
          message={`授权范围共 ${totalAuthorized} 篇文档，本批仅选中 ${selectedCount} 篇（单批上限 ${batchSize} 篇），剩余 ${remainingCount} 篇需后续分批续跑；本批完成不代表全量覆盖。`}
        />
      )}
      {preview.will_use_extractive_fallback && (
        <Alert type="warning" showIcon message="当前未配置可用 Chat 摘要模型，任务将回退为原文摘录模式（不会标注为 AI 总结）。" />
      )}
      {preview.warnings && preview.warnings.length > 0 && (
        <Alert type="warning" showIcon message={preview.warnings.join('；')} />
      )}
      <Descriptions size="small" bordered column={2}>
        <Descriptions.Item label="授权范围总文档数">{totalAuthorized} 篇</Descriptions.Item>
        <Descriptions.Item label="本批选中 / 单批上限">{selectedCount} / {batchSize} 篇</Descriptions.Item>
        <Descriptions.Item label="剩余待续批文档">
          {remainingCount} 篇 {remainingCount > 0 && <Tag color="orange">需分批</Tag>}
        </Descriptions.Item>
        <Descriptions.Item label="涉及章节数">{preview.section_count} 节</Descriptions.Item>
        <Descriptions.Item label="估算输入 Token">{estInputTokens.toLocaleString()}</Descriptions.Item>
        <Descriptions.Item label="调用次数预算">
          {maxCalls !== undefined ? `计划 ${budget?.planned_calls ?? '-'} 次 / 上限 ${maxCalls} 次` : '按批次策略控制'}
        </Descriptions.Item>
        <Descriptions.Item label="估算费用">
          <Tag color={costKnown ? 'blue' : 'default'}>{costLabel}</Tag>
        </Descriptions.Item>
        <Descriptions.Item label="模型可用态">
          <Tag color={preview.model_available ? 'green' : 'orange'}>
            {preview.model_available ? (preview.model_name || 'Chat 模型就绪') : '未配置模型'}
          </Tag>
        </Descriptions.Item>
        <Descriptions.Item label="输入清单指纹" span={2}>
          <Typography.Text code style={{ fontSize: 12 }}>{preview.manifest_digest}</Typography.Text>
        </Descriptions.Item>
      </Descriptions>
    </>
  );
}
