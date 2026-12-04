/**
 * 手工执行结果登记：逐步记录通过/失败/阻塞/未执行与实际结果，整体结论由测试人员明确选择，绝不自动判定通过。
 */
import { useMutation, useQuery } from '@tanstack/react-query';
import { App, Form, Input, Modal, Radio, Space, Typography } from 'antd';
import { useEffect } from 'react';
import { executionApi, type ManualResultUpdate } from '@/domains/test-management/api/executionApi';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import type { TestCaseOut, TestResultOut } from '@/shared/api/types';

interface ManualResultModalProps {
  projectId: number;
  runId: number;
  result: TestResultOut | null;
  onClose: () => void;
  onSaved: () => void;
}

interface StepSpec {
  action?: string;
  step?: string;
  expected?: string;
}

const STEP_OPTIONS = [
  { value: 'passed', label: '通过' },
  { value: 'failed', label: '失败' },
  { value: 'blocked', label: '阻塞' },
  { value: 'not_run', label: '未执行' },
];

export function ManualResultModal({ projectId, runId, result, onClose, onSaved }: ManualResultModalProps) {
  const { message } = App.useApp();
  const [form] = Form.useForm<ManualResultUpdate & { steps: { status: string; actual: string }[] }>();
  const caseQuery = useQuery({
    queryKey: ['project', projectId, 'test-case', result?.case_id],
    queryFn: () => httpClient.get<TestCaseOut>(`/projects/${projectId}/test-cases/${result!.case_id}`).then((r) => r.data),
    enabled: Boolean(result?.case_id),
  });
  const steps = (caseQuery.data?.steps ?? []) as StepSpec[];
  useEffect(() => {
    if (result) form.setFieldsValue({ status: 'passed', actual_result: '', comment: '', steps: steps.map(() => ({ status: 'passed', actual: '' })) });
  }, [result, steps.length, form]); // eslint-disable-line react-hooks/exhaustive-deps

  const save = useMutation({
    mutationFn: (values: ManualResultUpdate & { steps: { status: string; actual: string }[] }) =>
      executionApi.recordManual(projectId, runId, result!.id, {
        status: values.status,
        actual_result: values.actual_result ?? '',
        comment: values.comment ?? '',
        step_results: (values.steps ?? []).map((s, index) => ({ index, status: s.status as 'passed', actual: s.actual ?? '' })),
      }),
    onSuccess: () => {
      message.success('已登记实际结果');
      onSaved();
      onClose();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Modal
      open={Boolean(result)}
      title={`登记实际结果：${result?.case_title ?? ''}`}
      width={720}
      okText="保存结果"
      confirmLoading={save.isPending}
      onOk={() => form.validateFields().then((v) => save.mutate(v))}
      onCancel={onClose}
      destroyOnHidden
    >
      <Form form={form} layout="vertical">
        {caseQuery.data?.preconditions ? (
          <Typography.Paragraph type="secondary">前置条件：{caseQuery.data.preconditions}</Typography.Paragraph>
        ) : null}
        {steps.map((step, index) => (
          <Space key={index} direction="vertical" style={{ width: '100%', marginBottom: 8 }} size={4}>
            <Typography.Text strong>{`步骤 ${index + 1}：${step.action ?? step.step ?? ''}`}</Typography.Text>
            <Typography.Text type="secondary">预期：{step.expected || '—'}</Typography.Text>
            <Space wrap>
              <Form.Item name={['steps', index, 'status']} noStyle>
                <Radio.Group size="small" optionType="button" options={STEP_OPTIONS} />
              </Form.Item>
              <Form.Item name={['steps', index, 'actual']} noStyle>
                <Input size="small" placeholder="实际结果（可选）" style={{ width: 320 }} />
              </Form.Item>
            </Space>
          </Space>
        ))}
        <Form.Item label="整体结论" name="status" rules={[{ required: true }]}>
          <Radio.Group
            optionType="button"
            options={[
              { value: 'passed', label: '通过' },
              { value: 'failed', label: '失败' },
              { value: 'blocked', label: '阻塞' },
              { value: 'skipped', label: '跳过' },
            ]}
          />
        </Form.Item>
        <Form.Item label={`实际结果${caseQuery.data?.expected_result ? `（预期：${caseQuery.data.expected_result}）` : ''}`} name="actual_result">
          <Input.TextArea rows={3} maxLength={8000} />
        </Form.Item>
        <Form.Item label="备注 / 失败原因" name="comment">
          <Input.TextArea rows={2} maxLength={2000} />
        </Form.Item>
      </Form>
    </Modal>
  );
}
