/**
 * 缺陷列表筛选与跨页批量操作工具栏子组件。
 */
import { SendOutlined } from '@ant-design/icons';
import { App, Button, Input, Select, Space, Tag } from 'antd';
import {
  DEFECT_CATEGORY_OPTIONS,
  DEFECT_SEVERITY_OPTIONS,
  DEFECT_STATUSES,
} from '@/domains/defects/constants/defectOptions';

export { DEFECT_STATUSES };

interface DefectFilterToolbarProps {
  statusFilter?: string;
  severityFilter?: string;
  priorityFilter?: string;
  categoryFilter?: string;
  selectedCount: number;
  batchDeleteLoading: boolean;
  onSearch: (val: string) => void;
  onStatusChange: (val?: string) => void;
  onSeverityChange: (val?: string) => void;
  onPriorityChange: (val?: string) => void;
  onCategoryChange: (val?: string) => void;
  onClearSelection: () => void;
  onBatchStatus: (nextStatus: string) => void;
  onOpenShare: () => void;
  onBatchDelete: () => void;
}

export function DefectFilterToolbar({
  statusFilter,
  severityFilter,
  priorityFilter,
  categoryFilter,
  selectedCount,
  batchDeleteLoading,
  onSearch,
  onStatusChange,
  onSeverityChange,
  onPriorityChange,
  onCategoryChange,
  onClearSelection,
  onBatchStatus,
  onOpenShare,
  onBatchDelete,
}: DefectFilterToolbarProps) {
  const { modal } = App.useApp();
  return (
    <div className="atp-toolbar">
      <Space wrap>
        <Input.Search allowClear placeholder="搜索缺陷编号、标题或模块" style={{ width: 220 }} onSearch={onSearch} />
        <Select
          allowClear
          placeholder="状态"
          style={{ width: 115 }}
          value={statusFilter}
          onChange={onStatusChange}
          options={DEFECT_STATUSES.map((s) => ({ value: s, label: s }))}
        />
        <Select
          allowClear
          placeholder="归类"
          style={{ width: 105 }}
          value={categoryFilter}
          onChange={onCategoryChange}
          options={DEFECT_CATEGORY_OPTIONS.map(({ value, label }) => ({ value, label }))}
        />
        <Select
          allowClear
          placeholder="严重度"
          style={{ width: 105 }}
          value={severityFilter}
          onChange={onSeverityChange}
          options={DEFECT_SEVERITY_OPTIONS}
        />
        <Select
          allowClear
          placeholder="优先级"
          style={{ width: 95 }}
          value={priorityFilter}
          onChange={onPriorityChange}
          options={['P0', 'P1', 'P2', 'P3'].map((p) => ({ value: p, label: p }))}
        />
      </Space>
      {selectedCount > 0 && (
        <Space wrap>
          <Tag color="blue">跨页已选 {selectedCount} 条</Tag>
          <Button size="small" type="link" onClick={onClearSelection}>
            清空选择
          </Button>
          <Select
            size="small"
            placeholder="批量改状态..."
            style={{ width: 130 }}
            value={null}
            onChange={(val) => {
              if (!val) return;
              modal.confirm({
                title: '确认批量修改缺陷状态',
                content: `即将把跨页已选中的 ${selectedCount} 条缺陷状态统一修改为「${val}」，确认继续？`,
                okText: '确认修改',
                cancelText: '取消',
                onOk: () => onBatchStatus(val),
              });
            }}
            options={DEFECT_STATUSES.map((s) => ({ value: s, label: s }))}
          />
          <Button size="small" type="primary" ghost icon={<SendOutlined />} onClick={onOpenShare}>
            推送飞书 / 分享
          </Button>
          <Button
            size="small"
            danger
            loading={batchDeleteLoading}
            onClick={() => {
              modal.confirm({
                title: '确认批量删除缺陷',
                content: `即将把跨页已选中的 ${selectedCount} 条缺陷移入回收站，确认继续？`,
                okText: '确认删除',
                okButtonProps: { danger: true },
                cancelText: '取消',
                onOk: () => onBatchDelete(),
              });
            }}
          >
            批量删除
          </Button>
        </Space>
      )}
    </div>
  );
}
