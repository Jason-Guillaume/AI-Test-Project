/**
 * 新建与编辑共用的用例设计字段：标题、编号、目录、分类、优先级、标签、需求/测试点关联（均可选）、前置条件、结构化步骤与总体预期。
 * 用例类型只描述设计归类，执行方式由“执行绑定”决定；默认手工用例，不隐式声明幂等。
 */
import { Form, Input, Select, Space } from 'antd';
import type { FormInstance } from 'antd';
import { httpClient } from '@/shared/api/httpClient';
import type { Paginated, TestSuiteOut } from '@/shared/api/types';
import { RemoteResourceSelect } from '@/shared/components/RemoteResourceSelect';
import { SortableStepsEditor, type EditableTestStep } from '@/shared/components/SortableStepsEditor';

interface TitledRow {
  id: number;
  title: string;
  code?: string;
}

export const CASE_TYPE_OPTIONS = [
  { value: 'manual', label: '功能（手工）' },
  { value: 'api', label: '接口' },
  { value: 'web', label: 'Web UI' },
  { value: 'scenario', label: '业务场景' },
  { value: 'script', label: '脚本' },
];

function pagedFetcher(url: string, extra?: Record<string, unknown>) {
  return async (params: { page: number; page_size: number; keyword?: string }) => {
    const data = (await httpClient.get<Paginated<TitledRow>>(url, { params: { ...params, ...extra } })).data;
    return { items: data.items.map((r) => ({ value: r.id, label: `${r.code ? `${r.code} ` : `#${r.id} `}${r.title}` })), total: data.total };
  };
}

interface CaseEditorFieldsProps {
  projectId: number;
  form: FormInstance;
  suites: TestSuiteOut[];
  steps: EditableTestStep[];
  onStepsChange: (next: EditableTestStep[]) => void;
  showChangeNote: boolean;
}

export function CaseEditorFields({ projectId, form, suites, steps, onStepsChange, showChangeNote }: CaseEditorFieldsProps) {
  const requirementId = Form.useWatch('requirement_id', form) as number | undefined;
  return (
    <>
      <Form.Item name="title" label="用例标题" rules={[{ required: true, message: '请输入用例标题' }]}>
        <Input maxLength={255} />
      </Form.Item>
      <Space wrap size={12}>
        <Form.Item name="external_id" label="用例编号" style={{ width: 170 }} tooltip="可用于代码中 allure.label('case_key', ...) 显式映射">
          <Input placeholder="如 TC-ORDER-001" maxLength={120} />
        </Form.Item>
        <Form.Item name="suite_id" label="所属目录" style={{ width: 200 }}>
          <Select allowClear placeholder="未分类" options={suites.map((s) => ({ value: s.id, label: s.name }))} />
        </Form.Item>
        <Form.Item name="case_type" label="测试类别" style={{ width: 140 }}>
          <Select options={CASE_TYPE_OPTIONS} />
        </Form.Item>
        <Form.Item name="priority" label="优先级" style={{ width: 95 }}>
          <Select options={['P0', 'P1', 'P2', 'P3'].map((v) => ({ value: v, label: v }))} />
        </Form.Item>
        <Form.Item name="category" label="分类" style={{ width: 130 }}>
          <Input placeholder="functional" />
        </Form.Item>
        <Form.Item name="tags" label="标签" style={{ width: 220 }}>
          <Select mode="tags" placeholder="回车添加标签" />
        </Form.Item>
      </Space>
      <Space wrap size={12}>
        <Form.Item name="requirement_id" label="关联需求（可选）" style={{ width: 300 }}>
          <RemoteResourceSelect allowClear placeholder="搜索需求" queryKeyPrefix={['project', projectId, 'case-editor-req']}
            fetchPage={pagedFetcher(`/projects/${projectId}/test-requirements`)}
            onChange={() => form.setFieldValue('test_point_id', undefined)} />
        </Form.Item>
        <Form.Item name="test_point_id" label="关联测试点（可选）" style={{ width: 300 }} tooltip="测试点所属需求必须与用例需求一致">
          <RemoteResourceSelect key={requirementId ?? 'all'} allowClear placeholder="搜索测试点"
            queryKeyPrefix={['project', projectId, 'case-editor-point', requirementId ?? 0]}
            fetchPage={pagedFetcher(`/projects/${projectId}/test-points`, requirementId ? { requirement_id: requirementId } : undefined)} />
        </Form.Item>
        {showChangeNote ? (
          <Form.Item name="change_note" label="版本变更说明" style={{ width: 220 }}>
            <Input placeholder="例如：补充异常断言" />
          </Form.Item>
        ) : null}
      </Space>
      <Form.Item name="preconditions" label="前置条件">
        <Input.TextArea rows={2} placeholder="环境、账号或数据前置要求" />
      </Form.Item>
      <Form.Item label="测试步骤（每步可填写预期与数据引用）">
        <SortableStepsEditor steps={steps} onChange={onStepsChange} />
      </Form.Item>
      <Form.Item name="expected_result" label="总体预期结果">
        <Input.TextArea rows={2} />
      </Form.Item>
    </>
  );
}
