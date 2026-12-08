/**
 * 接口自动匹配候选明细表：展示用例当前主/辅关联、命中接口与证据层级、竞争候选消歧选择器与勾选状态。
 */
import { Checkbox, Select, Space, Table, Tag, Tooltip, Typography } from 'antd';
import type { Schemas } from '@/shared/api/types';
import { EmptyState } from '@/shared/components/StateViews';
import { MethodTag } from '@/shared/components/StatusTag';

type Candidate = Schemas['AutoBindCandidateOut'];

const EVIDENCE_META: Record<string, { label: string; color: string }> = {
  explicit_endpoint: { label: '显式接口', color: 'green' },
  step: { label: '步骤', color: 'blue' },
  precondition: { label: '前置条件', color: 'orange' },
  title: { label: '标题', color: 'default' },
};

const MATCH_TIER_LABELS: Record<string, string> = {
  exact_route: '精确路由',
  parameterized_route: '参数化路由',
  normalized_route: '归一化兜底',
};

const ACTION_META: Record<string, { label: string; color: string }> = {
  bind: { label: '新建绑定', color: 'success' },
  rebind: { label: '覆盖改绑', color: 'warning' },
  skip_already_bound: { label: '保留已绑', color: 'default' },
  review_ambiguous: { label: '歧义待审', color: 'error' },
  review_precondition_only: { label: '仅前置命中', color: 'orange' },
  unmatched: { label: '未命中', color: 'default' },
};

interface ApiAutoBindCandidatesTableProps {
  candidates: Candidate[];
  loading: boolean;
  checkedCaseIds: Set<number>;
  chosenTargetByCase: Record<number, number>;
  onToggleCase: (caseId: number, checked: boolean) => void;
  onSelectCompetingApi: (caseId: number, apiId: number) => void;
}

function canCheckCandidate(c: Candidate, chosenApiId?: number): boolean {
  if (c.is_ambiguous) {
    return Boolean(chosenApiId ?? c.matched_api_definition_id);
  }
  return c.selectable && Boolean(chosenApiId ?? c.matched_api_definition_id);
}

export function ApiAutoBindCandidatesTable({
  candidates,
  loading,
  checkedCaseIds,
  chosenTargetByCase,
  onToggleCase,
  onSelectCompetingApi,
}: ApiAutoBindCandidatesTableProps) {
  return (
    <Table<Candidate>
      size="small"
      rowKey="case_id"
      loading={loading}
      dataSource={candidates}
      pagination={{ pageSize: 8, hideOnSinglePage: true, showTotal: (t) => `共 ${t} 条候选` }}
      scroll={{ x: 960 }}
      locale={{ emptyText: <EmptyState description="当前范围内没有可扫描的活跃测试用例" /> }}
      columns={[
        {
          title: '确认',
          width: 56,
          render: (_, r) => {
            const targetId = chosenTargetByCase[r.case_id] ?? r.matched_api_definition_id ?? undefined;
            const enabled = canCheckCandidate(r, targetId);
            return (
              <Checkbox
                checked={checkedCaseIds.has(r.case_id)}
                disabled={!enabled}
                onChange={(e) => onToggleCase(r.case_id, e.target.checked)}
              />
            );
          },
        },
        {
          title: '用例',
          width: 210,
          ellipsis: true,
          render: (_, r) => (
            <Space direction="vertical" size={0} style={{ maxWidth: 195 }}>
              <Space size={4}>
                <Typography.Text strong>{r.case_key}</Typography.Text>
                <Tag style={{ margin: 0 }}>v{r.case_version}</Tag>
              </Space>
              <Typography.Text ellipsis={{ tooltip: r.case_title }} style={{ fontSize: 12 }}>
                {r.case_title}
              </Typography.Text>
            </Space>
          ),
        },
        {
          title: '当前关联',
          width: 200,
          render: (_, r) => {
            const secondary = r.current_secondary_links ?? [];
            if (!r.current_primary_api_label && secondary.length === 0) {
              return <Typography.Text type="secondary">未关联</Typography.Text>;
            }
            return (
              <Space direction="vertical" size={2}>
                {r.current_primary_api_label ? (
                  <Tag color="blue" style={{ margin: 0 }}>主: {r.current_primary_api_label}</Tag>
                ) : null}
                {secondary.length > 0 ? (
                  <Tooltip title={secondary.map((s) => `${s.method} ${s.path}`).join('；')}>
                    <Tag style={{ margin: 0 }}>辅 +{secondary.length}</Tag>
                  </Tooltip>
                ) : null}
              </Space>
            );
          },
        },
        {
          title: '匹配结果与证据层级',
          width: 320,
          render: (_, r) => {
            const ev = EVIDENCE_META[r.evidence_tier];
            const tierLabel = MATCH_TIER_LABELS[r.match_tier];
            const competing = r.competing_candidates ?? [];
            const selectedId = chosenTargetByCase[r.case_id] ?? r.matched_api_definition_id ?? undefined;
            return (
              <Space direction="vertical" size={4} style={{ width: '100%' }}>
                <Space size={4} wrap>
                  {ev ? <Tag color={ev.color} style={{ margin: 0 }}>{ev.label}</Tag> : null}
                  {tierLabel ? <Tag style={{ margin: 0 }}>{tierLabel}</Tag> : null}
                  {r.is_ambiguous ? <Tag color="error" style={{ margin: 0 }}>歧义竞争 ({competing.length})</Tag> : null}
                </Space>
                {competing.length > 1 ? (
                  <Select
                    size="small"
                    style={{ width: 290 }}
                    placeholder="请选择竞争候选中的目标接口"
                    value={selectedId}
                    onChange={(val) => onSelectCompetingApi(r.case_id, val)}
                    options={competing.map((c) => ({
                      value: c.api_definition_id,
                      label: `${c.method} ${c.path}${c.name ? ` (${c.name})` : ''}`,
                    }))}
                  />
                ) : r.matched_path ? (
                  <Space size={4}>
                    {r.matched_method ? <MethodTag method={r.matched_method} /> : null}
                    <Typography.Text code style={{ fontSize: 12 }}>{r.matched_path}</Typography.Text>
                  </Space>
                ) : (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>无匹配接口</Typography.Text>
                )}
              </Space>
            );
          },
        },
        {
          title: '建议动作',
          width: 175,
          render: (_, r) => {
            const act = ACTION_META[r.proposed_action] ?? { label: r.proposed_action, color: 'default' };
            return (
              <Tooltip title={r.reason}>
                <Space direction="vertical" size={2}>
                  <Tag color={act.color} style={{ margin: 0 }}>{act.label}</Tag>
                  <Typography.Text type="secondary" ellipsis style={{ fontSize: 12, maxWidth: 160 }}>
                    {r.reason}
                  </Typography.Text>
                </Space>
              </Tooltip>
            );
          },
        },
      ]}
    />
  );
}
