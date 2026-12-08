/**
 * 测试用例导入校验预览表与导入结果汇总子组件（支持目录变更摘要、跨项目接口未解析警告、preview_digest 锁提示与失败行 CSV 下载）。
 */
import { DownloadOutlined } from '@ant-design/icons';
import { Alert, Button, Segmented, Space, Statistic, Table, Tag, Typography } from 'antd';
import { useMemo, useState } from 'react';
import type { Schemas } from '@/shared/api/types';
import { downloadCsvRows } from '@/shared/lib/fileDownload';

interface TestCaseImportPreviewStepProps {
  preview: Schemas['ImportPreviewOut'];
  defaultSuiteName?: string;
  digestStale?: boolean;
  digestConflictMsg?: string | null;
  busy?: boolean;
  onRePreview?: () => void;
}

export function TestCaseImportPreviewStep({
  preview,
  defaultSuiteName,
  digestStale = false,
  digestConflictMsg = null,
  busy = false,
  onRePreview,
}: TestCaseImportPreviewStepProps) {
  const [filterMode, setFilterMode] = useState<'all' | 'issues'>('all');
  const isMultiSheet = (preview.selected_sheets?.length ?? 0) > 1;
  const hasApiColumn = preview.items.some((it) => Boolean(it.mapped_api_label || it.api_path));
  const suiteTargets = useMemo(() => {
    const set = new Set<string>();
    for (const it of preview.items) set.add(it.suite_path || defaultSuiteName || '默认套件/根目录');
    return Array.from(set);
  }, [preview.items, defaultSuiteName]);

  const visibleItems = useMemo(() => {
    if (filterMode === 'all') return preview.items;
    return preview.items.filter(
      (it) => !it.valid || Boolean(it.duplicate_reason) || it.api_link_unresolved || (it.warnings?.length ?? 0) > 0,
    );
  }, [preview.items, filterMode]);

  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      {(digestConflictMsg || digestStale) && (
        <Alert
          type={digestConflictMsg ? 'error' : 'warning'}
          showIcon
          message={digestConflictMsg ? '预览快照已失效（HTTP 409）' : '配置或文件已变更，请重新校验预览'}
          description={digestConflictMsg ?? '工作表、映射或冲突策略发生修改，需重新校验生成新的 preview_digest 快照后才能确认导入。'}
          action={onRePreview ? <Button size="small" type="primary" loading={busy} onClick={onRePreview}>重新校验预览</Button> : undefined}
        />
      )}
      <div className="atp-metrics atp-surface">
        <Statistic title="总行数" value={preview.total_rows} />
        <Statistic title="通过校验" value={preview.valid_rows} />
        <Statistic title="异常行" value={preview.invalid_rows} />
        <Statistic title="重复行" value={preview.duplicate_rows} />
        <Statistic title="未解析接口" value={preview.unresolved_api_links} />
      </div>
      {preview.is_native_format && (
        <Alert type="success" showIcon message="已识别平台原生双表 XLSX 格式（Cases + Steps），将完整保留有序步骤、单步预期、数据引用与便携接口列；导入后审批态默认为草稿。" />
      )}
      {preview.lossy_warning && <Alert type="warning" showIcon message={preview.lossy_warning} />}
      {preview.unresolved_api_links > 0 && (
        <Alert
          type="warning"
          showIcon
          message={`跨项目接口提示：共有 ${preview.unresolved_api_links} 条用例携带便携接口标识（api_method / api_path），但未在当前项目匹配到对应接口；导入后将保留文本提示而不绑定接口 ID。`}
        />
      )}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <Space size={6} wrap>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>涉及目标目录：</Typography.Text>
          {suiteTargets.slice(0, 5).map((s) => <Tag key={s} style={{ margin: 0 }}>{s}</Tag>)}
          {suiteTargets.length > 5 && <Tag style={{ margin: 0 }}>+{suiteTargets.length - 5} 个目录</Tag>}
          {preview.preview_digest && !digestStale && !digestConflictMsg && (
            <Tag color="green" style={{ margin: 0 }}>快照已锁定 {preview.preview_digest.slice(0, 10)}</Tag>
          )}
        </Space>
        <Segmented
          size="small"
          value={filterMode}
          onChange={(v) => setFilterMode(v as 'all' | 'issues')}
          options={[
            { label: `全部行 (${preview.items.length})`, value: 'all' },
            { label: `异常/重复/提示 (${preview.invalid_rows + preview.duplicate_rows})`, value: 'issues' },
          ]}
        />
      </div>
      <Table
        size="small"
        rowKey={(row, idx) => `${row.sheet_name ?? ''}-${row.row}-${idx ?? 0}`}
        pagination={{ pageSize: 8, hideOnSinglePage: true }}
        dataSource={visibleItems}
        scroll={{ x: 820 }}
        columns={[
          ...(isMultiSheet ? [{ title: '工作表', dataIndex: 'sheet_name', width: 115, ellipsis: true }] : []),
          { title: '行号', dataIndex: 'row', width: 60 },
          { title: '目标目录', dataIndex: 'suite_path', width: 140, ellipsis: true, render: (v: string) => v || defaultSuiteName || '默认套件' },
          { title: '标题', dataIndex: 'title', ellipsis: true },
          ...(hasApiColumn ? [{
            title: '接口关联', width: 185, ellipsis: true,
            render: (_: unknown, r: Schemas['ImportRowPreview']) => {
              if (r.mapped_api_label) return <Tag color="cyan">{r.mapped_api_label}</Tag>;
              if (r.api_link_unresolved) return <Tag color="warning">未解析: {r.api_method} {r.api_path}</Tag>;
              return '—';
            },
          }] : []),
          { title: '优先级', dataIndex: 'priority', width: 65 },
          { title: '步骤', key: 'steps', width: 58, render: (_, r) => r.steps?.length ?? 0 },
          {
            title: '校验与重复状态', key: 'status', width: 235,
            render: (_, row) => {
              if (!row.valid) {
                return (
                  <Space direction="vertical" size={2}>
                    <Tag color="error">校验失败</Tag>
                    <Typography.Text type="danger" style={{ fontSize: 12 }}>{(row.errors ?? []).join('；')}</Typography.Text>
                  </Space>
                );
              }
              if (row.duplicate_reason) {
                return (
                  <Space direction="vertical" size={2}>
                    <Tag color="warning">重复</Tag>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>{row.duplicate_reason}</Typography.Text>
                  </Space>
                );
              }
              if ((row.warnings?.length ?? 0) > 0) {
                return (
                  <Space direction="vertical" size={2}>
                    <Tag color="processing">可导入（含提示）</Tag>
                    <Typography.Text type="warning" style={{ fontSize: 12 }}>{(row.warnings ?? []).join('；')}</Typography.Text>
                  </Space>
                );
              }
              return <Tag color="success">可导入</Tag>;
            },
          },
        ]}
      />
    </Space>
  );
}

export function TestCaseImportResultStep({ result }: { result: Schemas['ImportConfirmOut'] }) {
  const hasFailures = result.failed > 0;
  const handleDownloadErrors = () => {
    const errItems = result.errors ?? [];
    const hasSheet = errItems.some((err) => Boolean(err.sheet_name));
    const headers = hasSheet ? ['工作表', '行号', '用例标题', '失败原因'] : ['行号', '用例标题', '失败原因'];
    const rows = errItems.map((err) => [
      ...(hasSheet ? [err.sheet_name ?? ''] : []),
      err.row ?? '',
      err.title ?? '',
      Array.isArray(err.errors) ? err.errors.join('；') : String(err.errors ?? ''),
    ]);
    downloadCsvRows(headers, rows, `case_import_errors_${Date.now()}.csv`);
  };

  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <Alert
        type={hasFailures ? 'warning' : 'success'}
        showIcon
        message={hasFailures ? `当前文件导入部分完成：存在 ${result.failed} 行校验失败，请下载失败明细修正` : '当前文件用例导入完成'}
        action={hasFailures ? <Button size="small" icon={<DownloadOutlined />} onClick={handleDownloadErrors}>下载失败行明细 CSV</Button> : undefined}
      />
      <div className="atp-metrics atp-surface">
        <Statistic title="新增用例" value={result.created} />
        <Statistic title="覆盖更新" value={result.updated} />
        <Statistic title="跳过重复" value={result.skipped} />
        <Statistic title="校验失败" value={result.failed} />
        <Statistic title="新建套件" value={result.suites_created} />
      </div>
    </Space>
  );
}
