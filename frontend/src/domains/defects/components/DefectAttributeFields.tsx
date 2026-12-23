/**
 * 新建缺陷右侧属性栏：归属模块、归类、严重度、优先级、指派人与关联测试用例。
 */
import { Form, Input, Select, Typography } from 'antd';
import {
  DEFECT_CATEGORY_OPTIONS,
  DEFECT_PRIORITY_OPTIONS,
  DEFECT_SEVERITY_OPTIONS,
} from '@/domains/defects/constants/defectOptions';
import type { ProjectMemberOut, Schemas } from '@/shared/api/types';

interface DefectAttributeFieldsProps {
  members: ProjectMemberOut[];
  membersLoading: boolean;
  cases: Schemas['TestCaseOut'][];
  casesLoading: boolean;
  onCaseSearch: (keyword: string) => void;
}

export function DefectAttributeFields({
  members,
  membersLoading,
  cases,
  casesLoading,
  onCaseSearch,
}: DefectAttributeFieldsProps) {
  return (
    <div
      style={{
        padding: 14,
        borderRadius: 6,
        border: '1px solid var(--ant-color-border-secondary, #e8e8e8)',
        background: 'var(--ant-color-fill-quaternary, #fafafa)',
      }}
    >
      <Typography.Text strong style={{ display: 'block', marginBottom: 12 }}>
        缺陷属性
      </Typography.Text>
      <Form.Item name="module_name" label="所属模块">
        <Input placeholder="例如：用户登录 / 订单结算" maxLength={120} />
      </Form.Item>
      <Form.Item name="category" label="缺陷归类" rules={[{ required: true, message: '请选择缺陷归类' }]}>
        <Select options={DEFECT_CATEGORY_OPTIONS.map(({ value, label }) => ({ value, label }))} />
      </Form.Item>
      <Form.Item name="severity" label="严重程度">
        <Select options={DEFECT_SEVERITY_OPTIONS} />
      </Form.Item>
      <Form.Item name="priority" label="优先级">
        <Select options={DEFECT_PRIORITY_OPTIONS} />
      </Form.Item>
      <Form.Item name="assignee_user_id" label="指派给">
        <Select
          allowClear
          showSearch
          optionFilterProp="label"
          loading={membersLoading}
          placeholder="选择处理人（可暂不指派）"
          options={members.map((m) => ({
            value: m.user_id,
            label: m.full_name ? `${m.full_name} (${m.username})` : m.username,
          }))}
        />
      </Form.Item>
      <Form.Item name="linked_case_id" label="关联测试用例" style={{ marginBottom: 0 }}>
        <Select
          allowClear
          showSearch
          filterOption={false}
          loading={casesLoading}
          onSearch={onCaseSearch}
          placeholder="输入关键词检索用例"
          options={cases.map((c) => ({
            value: c.id,
            label: `${c.external_id || `#${c.id}`} · ${c.title}`,
          }))}
        />
      </Form.Item>
    </div>
  );
}
