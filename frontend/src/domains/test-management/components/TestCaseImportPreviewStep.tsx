/**
 * 测试用例导入校验预览表与导入结果汇总子组件（支持失败行 CSV 下载）。
 */
import { DownloadOutlined } from '@ant-design/icons';
import { Alert, Button, Space, Statistic, Table, Tag, Typography } from 'antd';
import type { Schemas } from '@/shared/api/types';
import { downloadCsvRows } from '@/shared/lib/fileDownload';

export function TestCaseImportPreviewStep({ preview }: { preview: Schemas['ImportPreviewOut'] }) {
  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <div className="atp-metrics atp-surface">
        <Statistic title="总行数" value={preview.total_rows} />
        <Statistic title="通过校验" value={preview.valid_rows} />
        <Statistic title="异常行" value={preview.invalid_rows} />
        <Statistic title="重复行" value={preview.duplicate_rows} />
      </div>
      {preview.is_native_format && (
        <Alert
          type="success"
          showIcon
          message="已识别平台原生双表 XLSX 格式（Cases + Steps），将完整保留有序步骤、单步预期与数据引用；导入后审批态默认为草稿。"
        />
      )}
      {preview.lossy_warning && <Alert type="warning" showIcon message={preview.lossy_warning} />}
      <Table
        size="small"
        rowKey={(row) => `${row.row}-${row.title}`}
        pagination={{ pageSize: 8, hideOnSinglePage: true }}
        dataSource={preview.items}
        columns={[
          { title: '行号', dataIndex: 'row', width: 65 },
          { title: '套件路径', dataIndex: 'suite_path', width: 140, ellipsis: true, render: (v: string) => v || '默认套件' },
          { title: '标题', dataIndex: 'title', ellipsis: true },
          { title: '优先级', dataIndex: 'priority', width: 70 },
          { title: '步骤数', key: 'steps', width: 72, render: (_, r) => r.steps?.length ?? 0 },
          {
            title: '校验与重复状态',
            key: 'status',
            width: 240,
            render: (_, row) => {
              if (!row.valid) {
                return (
                  <Space direction="vertical" size={2}>
                    <Tag color="error">校验失败</Tag>
                    <Typography.Text type="danger" style={{ fontSize: 12 }}>
                      {(row.errors ?? []).join('；')}
                    </Typography.Text>
                  </Space>
                );
              }
              if (row.duplicate_reason) {
                return (
                  <Space direction="vertical" size={2}>
                    <Tag color="warning">重复</Tag>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      {row.duplicate_reason}
                    </Typography.Text>
                  </Space>
                );
              }
              const rowWarnings = (row as { warnings?: string[] }).warnings ?? [];
              if (rowWarnings.length > 0) {
                return (
                  <Space direction="vertical" size={2}>
                    <Tag color="processing">可导入（含关联提示）</Tag>
                    <Typography.Text type="warning" style={{ fontSize: 12 }}>
                      {rowWarnings.join('；')}
                    </Typography.Text>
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
    const rows = (result.errors ?? []).map((err) => [
      err.row ?? '',
      err.title ?? '',
      Array.isArray(err.errors) ? err.errors.join('；') : String(err.errors ?? ''),
    ]);
    downloadCsvRows(['行号', '用例标题', '失败原因'], rows, `case_import_errors_${Date.now()}.csv`);
  };

  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <Alert
        type={hasFailures ? 'warning' : 'success'}
        showIcon
        message={
          hasFailures
            ? `导入部分完成：存在 ${result.failed} 行校验失败，请下载失败明细修正后重新导入`
            : '用例导入全部完成'
        }
        action={
          hasFailures ? (
            <Button size="small" icon={<DownloadOutlined />} onClick={handleDownloadErrors}>
              下载失败行明细 CSV
            </Button>
          ) : undefined
        }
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
