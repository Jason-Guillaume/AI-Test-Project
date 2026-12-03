/**
 * 业务页上下文友好展示条（用于 SuperAgentPanel）：
 * - 使用自然中文资源名称展示当前选中对象与版本，隐藏原始路由与底层鉴权术语；
 * - 对比已钉选的对话上下文范围，当页面切换或选中资源变更时提示确认，绝不静默篡改会话范围。
 */
import { SwapOutlined } from '@ant-design/icons';
import { Alert, Button, Space, Tag, Typography } from 'antd';
import type { PageContextState } from '@/shared/context/PageContext';

const RESOURCE_LABELS: Record<string, string> = {
  test_case: '测试用例',
  api_definition: '接口定义',
  api_request: '接口请求',
  scenario_flow: '业务场景',
  web_step: 'Web 自动化',
  script: '自动化脚本',
  knowledge_base: '知识库',
  knowledge_document: '知识库文档',
  defect: '缺陷',
  report: '测试报告',
  requirement: '需求',
  test_plan: '测试计划',
  mock_rule: 'Mock 规则',
  data_template: '数据模板',
  pipeline: '本地流水线',
};

export function describePageContext(ctx: PageContextState): string {
  const label = ctx.resource_type ? (RESOURCE_LABELS[ctx.resource_type] ?? ctx.resource_type) : '';
  const selected = ctx.selected_resource_ids.length;
  const focused = ctx.resource_ids.length;
  if (label && selected > 0) return `已选 ${selected} 条${label}`;
  if (label && focused > 0) return `当前 ${label} (${focused})`;
  if (label) return `当前${label}页面`;
  return '当前项目';
}

export function buildScopeSignature(ctx: Record<string, unknown> | PageContextState | undefined): string {
  if (!ctx) return '';
  const rt = String(ctx.resource_type ?? '');
  const sel = Array.isArray(ctx.selected_resource_ids) ? [...ctx.selected_resource_ids].sort().join(',') : '';
  const ids = Array.isArray(ctx.resource_ids) ? [...ctx.resource_ids].sort().join(',') : '';
  const rev = String(ctx.resource_revision ?? '');
  return `${rt}|${sel}|${ids}|${rev}`;
}

interface FriendlyContextBarProps {
  projectName: string;
  currentContext: PageContextState;
  pinnedContext?: Record<string, unknown> | null;
  hasActiveMessages: boolean;
  onSyncScope: () => void;
  onStartScopedChat: () => void;
  onKeepPinned: () => void;
  scopeDismissed: boolean;
}

export function FriendlyContextBar({
  projectName, currentContext, pinnedContext, hasActiveMessages,
  onSyncScope, onStartScopedChat, onKeepPinned, scopeDismissed,
}: FriendlyContextBarProps) {
  const currentLabel = describePageContext(currentContext);
  const pinnedLabel = pinnedContext && typeof pinnedContext === 'object' && pinnedContext.resource_type
    ? describePageContext({
      ...currentContext,
      resource_type: String(pinnedContext.resource_type ?? ''),
      selected_resource_ids: Array.isArray(pinnedContext.selected_resource_ids) ? (pinnedContext.selected_resource_ids as number[]) : [],
      resource_ids: Array.isArray(pinnedContext.resource_ids) ? (pinnedContext.resource_ids as number[]) : [],
      resource_revision: (pinnedContext.resource_revision as string | number | null) ?? null,
    })
    : '';

  const pinnedSig = buildScopeSignature(pinnedContext ?? undefined);
  const currentSig = buildScopeSignature(currentContext);
  const scopeChanged = Boolean(
    hasActiveMessages && !scopeDismissed && pinnedSig && currentSig && pinnedSig !== currentSig,
  );

  return (
    <div className="atp-friendly-ctx">
      <Space wrap size={6} style={{ width: '100%', justifyContent: 'space-between' }}>
        <Space wrap size={6}>
          <Tag color="cyan" style={{ margin: 0 }}>{currentLabel}</Tag>
          {currentContext.resource_revision ? (
            <Tag style={{ margin: 0 }}>版本 v{String(currentContext.resource_revision)}</Tag>
          ) : null}
          {!currentContext.resource_type ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>{projectName}</Typography.Text>
          ) : null}
        </Space>
        {pinnedLabel && pinnedLabel !== currentLabel && hasActiveMessages ? (
          <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
            对话已锁定：{pinnedLabel}
          </Typography.Text>
        ) : null}
      </Space>

      {scopeChanged ? (
        <Alert
          type="info"
          showIcon
          icon={<SwapOutlined />}
          style={{ marginTop: 8 }}
          message={`页面上下文已变更为「${currentLabel}」`}
          description="是否将当前对话切换到新上下文，或保留原对话范围？"
          action={(
            <Space direction="vertical" size={4}>
              <Button size="small" type="primary" onClick={onSyncScope}>切换范围</Button>
              <Button size="small" onClick={onStartScopedChat}>新开对话</Button>
              <Button size="small" type="text" onClick={onKeepPinned}>保持原范围</Button>
            </Space>
          )}
        />
      ) : null}
    </div>
  );
}
