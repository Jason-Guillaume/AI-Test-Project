/**
 * 接口导入差异预览与逐文件确认结果展示子组件。
 */
import { Alert, Space, Statistic, Table, Tag, Typography } from 'antd';
import type { Schemas } from '@/shared/api/types';
import { MethodTag } from '@/shared/components/StatusTag';

export interface ApiImportSourcePreview {
  uid: string;
  label: string;
  sourceType: 'openapi' | 'curl' | 'postman' | 'bruno';
  content: string;
  preview?: Schemas['ApiImportPreviewResult'];
  error?: string;
}

export interface ApiImportSourceOutcome {
  uid: string;
  label: string;
  result?: Schemas['ApiImportResult'];
  error?: string;
  staleConflict?: boolean;
}

const ACTION_META: Record<string, { color: string; label: string }> = {
  create: { color: 'green', label: '新增' },
  update: { color: 'orange', label: '覆盖更新' },
  skip: { color: 'default', label: '跳过冲突' },
  unchanged: { color: 'blue', label: '无变更' },
  duplicate_in_batch: { color: 'gold', label: '批内重复' },
  error: { color: 'red', label: '校验异常' },
};

export function ApiImportPreviewStep({
  previews,
  conflictStrategy,
}: {
  previews: ApiImportSourcePreview[];
  conflictStrategy: 'skip' | 'overwrite';
}) {
  const totals = previews.reduce(
    (acc, item) => {
      if (!item.preview) return acc;
      acc.create += item.preview.to_create;
      acc.update += item.preview.to_update;
      acc.skip += item.preview.to_skip ?? 0;
      acc.unchanged += item.preview.unchanged;
      acc.err += item.preview.error_count ?? 0;
      return acc;
    },
    { create: 0, update: 0, skip: 0, unchanged: 0, err: 0 },
  );

  const rows = previews.flatMap((entry) =>
    (entry.preview?.diffs ?? []).map((diff, idx) => ({
      ...diff,
      key: `${entry.uid}-${idx}`,
      sourceLabel: entry.label,
    })),
  );
  const parseErrors = previews.filter((p) => p.error);

  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <div className="atp-metrics atp-surface">
        <Statistic title="预计新增" value={totals.create} />
        <Statistic title="预计覆盖更新" value={totals.update} />
        <Statistic title="预计跳过冲突" value={totals.skip} />
        <Statistic title="无变更" value={totals.unchanged} />
        <Statistic title="解析/校验异常" value={totals.err + parseErrors.length} />
      </div>
      {conflictStrategy === 'overwrite' && totals.update > 0 && (
        <Alert
          type="warning"
          showIcon
          message={`当前策略为「覆盖更新」，确认后将更新 ${totals.update} 条既有接口定义并递增版本号（预览阶段未写入任何数据）。`}
        />
      )}
      {parseErrors.map((err) => (
        <Alert key={err.uid} type="error" showIcon message={`${err.label}：${err.error}`} />
      ))}
      <Table
        size="small"
        rowKey="key"
        pagination={{ pageSize: 8, hideOnSinglePage: true }}
        dataSource={rows}
        columns={[
          { title: '来源', dataIndex: 'sourceLabel', width: 150, ellipsis: true },
          { title: '方法', dataIndex: 'method', width: 76, render: (v: string) => <MethodTag method={v} /> },
          { title: '路径', dataIndex: 'path', ellipsis: true },
          { title: '名称', dataIndex: 'name', width: 150, ellipsis: true },
          {
            title: '变更动作',
            dataIndex: 'action',
            width: 100,
            render: (v: string) => {
              const meta = ACTION_META[v] ?? { color: 'default', label: v };
              return <Tag color={meta.color}>{meta.label}</Tag>;
            },
          },
          {
            title: '影响详情',
            key: 'detail',
            render: (_, row) =>
              row.error ? (
                <Typography.Text type="danger">{row.error}</Typography.Text>
              ) : row.changed_fields?.length ? (
                <Typography.Text type="secondary">
                  变更字段：{row.changed_fields.join(', ')}
                  {row.existing_api_id ? `（#${row.existing_api_id} v${row.existing_version ?? 1}）` : ''}
                </Typography.Text>
              ) : row.existing_api_id ? (
                <Typography.Text type="secondary">既有接口 #{row.existing_api_id}</Typography.Text>
              ) : (
                '—'
              ),
          },
        ]}
      />
    </Space>
  );
}

export function ApiImportOutcomeStep({ outcomes }: { outcomes: ApiImportSourceOutcome[] }) {
  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      {outcomes.map((item) =>
        item.error ? (
          <Alert
            key={item.uid}
            type={item.staleConflict ? 'warning' : 'error'}
            showIcon
            message={`${item.label} 导入失败`}
            description={item.error}
          />
        ) : (
          <Alert
            key={item.uid}
            type="success"
            showIcon
            message={`${item.label} 导入完成`}
            description={`新增 ${item.result?.created ?? 0}，覆盖更新 ${item.result?.updated ?? 0}，跳过 ${item.result?.skipped ?? 0}，无变更 ${item.result?.unchanged ?? 0}，失败 ${item.result?.failed ?? 0}`}
          />
        ),
      )}
    </Space>
  );
}
