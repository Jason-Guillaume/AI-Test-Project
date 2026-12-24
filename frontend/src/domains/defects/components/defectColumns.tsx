/**
 * 缺陷列表表格列定义工厂：保持 DefectsPage 简洁并集中维护列宽、排序与行内操作。
 */
import { Button, Space, Tag, Tooltip } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { DEFECT_CATEGORY_COLOR, DEFECT_CATEGORY_LABEL } from '@/domains/defects/constants/defectOptions';
import type { DefectOut } from '@/shared/api/types';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

export function buildDefectColumns(
  onViewDetail: (defect: DefectOut) => void,
  onShare: (defectId: number) => void,
): ColumnsType<DefectOut> {
  return [
    {
      title: '编号',
      dataIndex: 'defect_key',
      width: 175,
      ellipsis: { showTitle: false },
      render: (v: string) => (
        <Tooltip title={v}>
          <Tag
            style={{
              marginInlineEnd: 0,
              maxWidth: '100%',
              overflow: 'hidden',
              textOverflow: 'ellipsis',
              verticalAlign: 'middle',
              fontVariantNumeric: 'tabular-nums',
            }}
          >
            {v}
          </Tag>
        </Tooltip>
      ),
    },
    { title: '缺陷标题', dataIndex: 'title', minWidth: 260, ellipsis: true, sorter: true },
    { title: '所属模块', dataIndex: 'module_name', width: 150, ellipsis: true, render: (v: string) => v || '—' },
    {
      title: '归类',
      dataIndex: 'category',
      width: 90,
      render: (v: string) => <Tag color={DEFECT_CATEGORY_COLOR[v] ?? 'default'}>{DEFECT_CATEGORY_LABEL[v] ?? v}</Tag>,
    },
    { title: '严重度', dataIndex: 'severity', width: 85, sorter: true, render: (v: string) => <StatusTag value={v} /> },
    { title: '优先级', dataIndex: 'priority', width: 75, sorter: true, render: (v: string) => <StatusTag value={v} /> },
    { title: '状态', dataIndex: 'status', width: 95, sorter: true, render: (v: string) => <StatusTag value={v} /> },
    { title: '创建时间', dataIndex: 'created_at', width: 155, render: (v: string) => formatDateTime(v) },
    {
      title: '操作',
      width: 135,
      fixed: 'right',
      render: (_, r) => (
        <Space size={0}>
          <Button size="small" type="link" onClick={() => onViewDetail(r)}>
            详情
          </Button>
          <Button size="small" type="link" onClick={() => onShare(r.id)}>
            推送飞书
          </Button>
        </Space>
      ),
    },
  ];
}
