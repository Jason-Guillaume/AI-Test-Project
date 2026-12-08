/**
 * 测试用例范围与格式导出弹窗：支持已选/当前筛选（含所选目录）/全部授权用例范围导出，保留便携接口标识（api_method / api_path）。
 */
import { useQuery } from '@tanstack/react-query';
import { Alert, App, Form, Modal, Radio, Space, Spin, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { ErrorState } from '@/shared/components/StateViews';
import { downloadBlob } from '@/shared/lib/fileDownload';

type ExportScope = 'selected' | 'filtered' | 'all';
type ExportFormat = 'xlsx' | 'csv' | 'xmind';

interface TestCaseExportModalProps {
  projectId: number;
  open: boolean;
  selectedIds: number[];
  selectedSuiteId?: number;
  includeDescendants?: boolean;
  keyword: string;
  reviewFilter?: string;
  priorityFilter?: string;
  caseTypeFilter?: string;
  onClose: () => void;
}

export function TestCaseExportModal({
  projectId,
  open,
  selectedIds,
  selectedSuiteId,
  includeDescendants = true,
  keyword,
  reviewFilter,
  priorityFilter,
  caseTypeFilter,
  onClose,
}: TestCaseExportModalProps) {
  const { message } = App.useApp();
  const hasFilters = Boolean(selectedSuiteId || keyword || reviewFilter || priorityFilter || caseTypeFilter);
  const defaultScope: ExportScope = selectedIds.length > 0 ? 'selected' : hasFilters ? 'filtered' : 'all';

  const [scope, setScope] = useState<ExportScope>(defaultScope);
  const [format, setFormat] = useState<ExportFormat>('xlsx');
  const [exporting, setExporting] = useState(false);

  useEffect(() => {
    if (open) {
      setScope(selectedIds.length > 0 ? 'selected' : hasFilters ? 'filtered' : 'all');
    }
  }, [open, selectedIds.length, hasFilters]);

  const buildParams = () => {
    if (scope === 'selected') return { scope: 'selected' as const, case_ids: selectedIds.join(',') };
    if (scope === 'filtered') {
      return {
        scope: 'filtered' as const,
        suite_id: selectedSuiteId,
        include_descendants: includeDescendants,
        keyword: keyword || undefined,
        review_status: reviewFilter,
        priority: priorityFilter,
        case_type: caseTypeFilter,
      };
    }
    return { scope: 'all' as const };
  };

  const countQuery = useQuery({
    queryKey: ['project', projectId, 'test-cases-export-count', scope, selectedIds, selectedSuiteId, includeDescendants, keyword, reviewFilter, priorityFilter, caseTypeFilter],
    queryFn: () => testManagementApi.countExportCases(projectId, buildParams()),
    enabled: open && (scope !== 'selected' || selectedIds.length > 0),
  });

  const handleConfirm = async () => {
    if (exporting) return;
    setExporting(true);
    try {
      const blob = await testManagementApi.exportCases(projectId, { format, ...buildParams() });
      downloadBlob(blob, `test-cases-project-${projectId}.${format}`);
      message.success(`导出完成（共 ${countQuery.data?.count ?? 0} 条）`);
      onClose();
    } catch (err) {
      message.error(getErrorMessage(err, '导出失败'));
    } finally {
      setExporting(false);
    }
  };

  const resolvedCount = countQuery.data?.count ?? 0;

  return (
    <Modal
      title="导出测试用例"
      open={open}
      onCancel={onClose}
      onOk={() => void handleConfirm()}
      okText="开始导出"
      confirmLoading={exporting}
      okButtonProps={{ disabled: countQuery.isPending || countQuery.isError || resolvedCount === 0 }}
      destroyOnHidden
    >
      <Form layout="vertical">
        <Form.Item label="导出范围（支持超出当前可见分页的全量范围）">
          <Radio.Group value={scope} onChange={(e) => setScope(e.target.value)}>
            <Space direction="vertical">
              <Radio value="selected" disabled={selectedIds.length === 0}>
                已选中的用例（selected · {selectedIds.length} 条）
              </Radio>
              <Radio value="filtered" disabled={!hasFilters}>
                当前筛选结果（filtered{selectedSuiteId ? ' · 含所选目录' : ''}）
              </Radio>
              <Radio value="all">
                全部授权用例（all · 项目内全部活跃用例）
              </Radio>
            </Space>
          </Radio.Group>
        </Form.Item>

        <Form.Item label="导出格式">
          <Radio.Group value={format} onChange={(e) => setFormat(e.target.value)}>
            <Space direction="vertical">
              <Radio value="xlsx">原生双表 XLSX（推荐：完整保留步骤、单步预期、数据引用与便携接口列 api_method / api_path，支持跨项目无损往返）</Radio>
              <Radio value="csv">CSV 表格（展示交换格式：保留接口方法/路径列与公式注入转义，复导入时单步数据引用可能简化）</Radio>
              <Radio value="xmind">XMind 脑图（展示评审格式：嵌套套件结构，适合评审浏览）</Radio>
            </Space>
          </Radio.Group>
        </Form.Item>

        {format !== 'xlsx' && (
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 12 }}
            message="提示：CSV / XMind 为展示交换格式；如需完整无损再导入，请选择「原生双表 XLSX」。"
          />
        )}

        {countQuery.isError ? (
          <ErrorState error={countQuery.error} onRetry={countQuery.refetch} title="导出数量统计失败" />
        ) : (
          <Typography.Text type="secondary">
            服务端实际可导出数量：
            {countQuery.isPending ? <Spin size="small" /> : <Typography.Text strong> {resolvedCount} 条</Typography.Text>}
          </Typography.Text>
        )}
      </Form>
    </Modal>
  );
}
