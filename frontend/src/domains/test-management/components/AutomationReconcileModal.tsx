/**
 * 代码自动化对账与标签审核弹窗（C5）：
 * 1. 待审核标签绑定（默认 partial）批量提升为完整覆盖；
 * 2. 遗留 pipeline:<id> 资产干跑分析与事务归并；
 * 3. 最近导入台账的未匹配 case_key 冲突/歧义原因查看。
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Modal, Space, Table, Tabs, Tag, Typography } from 'antd';
import { useState } from 'react';
import {
  executionApi,
  type AutomationLabelLinkRow,
  type LegacyReconcileReport,
} from '@/domains/test-management/api/executionApi';
import { getErrorMessage } from '@/shared/api/httpClient';

const REASON_LABELS: Record<string, string> = {
  duplicate_external_id: 'external_id 重复冲突',
  tc_id_ambiguity: 'TC-{id} 与编号歧义',
  archived_case: '目标用例已归档',
  not_found: '未找到匹配用例',
};

interface Props {
  projectId: number;
  open: boolean;
  onClose: () => void;
}

export function AutomationReconcileModal({ projectId, open, onClose }: Props) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [selectedLinkIds, setSelectedLinkIds] = useState<number[]>([]);
  const [dryReport, setDryReport] = useState<LegacyReconcileReport | null>(null);

  const labelLinks = useQuery({
    queryKey: ['project', projectId, 'automation-label-links'],
    queryFn: () => executionApi.listLabelLinks(projectId, 'partial'),
    enabled: open,
  });

  const ingestions = useQuery({
    queryKey: ['project', projectId, 'automation-ingestions'],
    queryFn: () => executionApi.listIngestions(projectId, 15),
    enabled: open,
  });

  const bulkPromote = useMutation({
    mutationFn: () =>
      executionApi.bulkReviewLinks(projectId, {
        link_ids: selectedLinkIds,
        coverage_role: 'full',
        reason: '人工对账弹窗批量审核提升为完整覆盖',
      }),
    onSuccess: (res) => {
      message.success(`已审核提升 ${res.updated} 条绑定为完整覆盖（full）`);
      setSelectedLinkIds([]);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'automation-label-links'] });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'automation-tests'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const reconcile = useMutation({
    mutationFn: (dryRun: boolean) => executionApi.reconcileLegacy(projectId, dryRun),
    onSuccess: (res) => {
      setDryReport(res);
      if (!res.dry_run) {
        message.success(`已完成归并：合并 ${res.applied_merges} 项，来源迁移 ${res.applied_rekeys} 项`);
        void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'automation-tests'] });
      }
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const unresolvedRows = (ingestions.data ?? []).flatMap((ing) =>
    (ing.unresolved ?? []).map((item, idx) => ({
      key: `${ing.id}-${idx}`,
      run_identity: `${ing.source_key} / ${ing.run_identity}`,
      case_key: String(item.case_key ?? ''),
      canonical_key: String(item.canonical_key ?? ''),
      reason: String(item.reason ?? 'not_found'),
    })),
  );

  return (
    <Modal open={open} title="代码自动化对账与标签审核" width={820} footer={null} onCancel={onClose} destroyOnHidden>
      <Tabs
        items={[
          {
            key: 'review',
            label: `待审核标签绑定 (${labelLinks.data?.length ?? 0})`,
            children: (
              <Space direction="vertical" style={{ width: '100%' }} size={10}>
                <Alert
                  type="info"
                  showIcon
                  message="由 case_key 标签自动创建的绑定默认为部分覆盖（partial），避免未核对测试自动通过业务用例；请审核后显式提升为完整覆盖。"
                />
                <Space>
                  <Button
                    type="primary"
                    size="small"
                    disabled={!selectedLinkIds.length}
                    loading={bulkPromote.isPending}
                    onClick={() => bulkPromote.mutate()}
                  >
                    批量提升为完整覆盖 ({selectedLinkIds.length})
                  </Button>
                </Space>
                <Table<AutomationLabelLinkRow>
                  rowKey="link_id"
                  size="small"
                  loading={labelLinks.isFetching}
                  dataSource={labelLinks.data ?? []}
                  pagination={{ pageSize: 8 }}
                  rowSelection={{
                    selectedRowKeys: selectedLinkIds,
                    onChange: (keys) => setSelectedLinkIds(keys.map(Number)),
                  }}
                  columns={[
                    { title: '用例', render: (_, r) => `#${r.case_id} ${r.case_title}`, ellipsis: true },
                    { title: '测试标识', dataIndex: 'canonical_key', ellipsis: true },
                    { title: '来源', dataIndex: 'source_key', width: 150, ellipsis: true },
                    { title: '当前角色', width: 90, render: (_, r) => <Tag color="gold">{r.coverage_role}</Tag> },
                  ]}
                />
              </Space>
            ),
          },
          {
            key: 'legacy',
            label: '遗留流水线资产归并',
            children: (
              <Space direction="vertical" style={{ width: '100%' }} size={12}>
                <Alert
                  type="warning"
                  showIcon
                  message="将历史上以 pipeline:<id> 作为来源的自动化资产归并到稳定的 repo:<id> / local_project:<id> 标识，所有历史执行结果保持完整。"
                />
                <Space>
                  <Button loading={reconcile.isPending} onClick={() => reconcile.mutate(true)}>
                    干跑分析（只读预览）
                  </Button>
                  <Button
                    type="primary"
                    danger
                    disabled={!dryReport || !dryReport.dry_run || (!dryReport.proposed_merges.length && !dryReport.proposed_rekeys.length)}
                    loading={reconcile.isPending}
                    onClick={() => reconcile.mutate(false)}
                  >
                    确认执行事务归并
                  </Button>
                </Space>
                {dryReport ? (
                  <Space direction="vertical" style={{ width: '100%' }} size={8}>
                    <Typography.Text>
                      扫描遗留资产 {dryReport.scanned_legacy_assets} 项：可合并 {dryReport.proposed_merges.length} 项，
                      来源迁移 {dryReport.proposed_rekeys.length} 项，无法自动归并 {dryReport.unresolved.length} 项。
                    </Typography.Text>
                    {dryReport.unresolved.length > 0 ? (
                      <Alert
                        type="info"
                        showIcon
                        message={`未解决项：${dryReport.unresolved.map((u) => String(u.canonical_key)).slice(0, 5).join('、')}`}
                      />
                    ) : null}
                  </Space>
                ) : null}
              </Space>
            ),
          },
          {
            key: 'unresolved',
            label: `待处理 case_key (${unresolvedRows.length})`,
            children: (
              <Table
                rowKey="key"
                size="small"
                loading={ingestions.isFetching}
                dataSource={unresolvedRows}
                pagination={{ pageSize: 8 }}
                locale={{ emptyText: '最近导入批次无未匹配或冲突的 case_key' }}
                columns={[
                  { title: 'case_key', dataIndex: 'case_key', width: 140 },
                  { title: '原因', dataIndex: 'reason', width: 160, render: (v: string) => <Tag color="orange">{REASON_LABELS[v] ?? v}</Tag> },
                  { title: '测试标识', dataIndex: 'canonical_key', ellipsis: true },
                  { title: '导入批次', dataIndex: 'run_identity', ellipsis: true },
                ]}
              />
            ),
          },
        ]}
      />
    </Modal>
  );
}
