/**
 * 测试用例详情与编辑抽屉：支持步骤拖拽编辑、断言配置、测试数据引用、版本变更对比与用例审核。
 */
import { CheckOutlined, CloseOutlined } from '@ant-design/icons';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { App, Button, Descriptions, Drawer, Form, Input, Select, Space, Tabs, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { SortableStepsEditor, type EditableTestStep } from '@/domains/test-management/components/SortableStepsEditor';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { TestCaseOut, TestSuiteOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { StatusTag } from '@/shared/components/StatusTag';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

function normalizeSteps(raw: unknown[]): EditableTestStep[] {
  return raw.map((item, idx) => {
    if (typeof item === 'object' && item !== null) {
      const obj = item as Record<string, unknown>;
      return {
        uid: `s-${idx}-${String(obj.action ?? '')}`,
        original: obj,
        action: String(obj.action ?? obj.step ?? ''),
        expected: String(obj.expected ?? ''),
        data_ref: obj.data_ref ? String(obj.data_ref) : '',
      };
    }
    return { uid: `s-${idx}`, action: String(item), expected: '' };
  });
}

export function TestCaseDetailDrawer({
  projectId,
  testCase,
  suites,
  onClose,
}: {
  projectId: number;
  testCase: TestCaseOut | null;
  suites: TestSuiteOut[];
  onClose: () => void;
}) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm();
  const [steps, setSteps] = useState<EditableTestStep[]>([]);
  const [assertionsText, setAssertionsText] = useState('[]');
  const [testDataText, setTestDataText] = useState('{}');
  const [reviewComment, setReviewComment] = useState('');

  useEffect(() => {
    if (!testCase) return;
    form.setFieldsValue({
      title: testCase.title,
      suite_id: testCase.suite_id ?? undefined,
      priority: testCase.priority,
      preconditions: testCase.preconditions,
      expected_result: testCase.expected_result,
      change_note: '',
    });
    setSteps(normalizeSteps(testCase.steps ?? []));
    setAssertionsText(safeJsonStringify(testCase.assertions ?? []));
    setTestDataText(safeJsonStringify(testCase.test_data ?? {}));
    setReviewComment('');
  }, [testCase, form]);

  const saveMutation = useMutation({
    mutationFn: async () => {
      if (!testCase) return;
      const values = await form.validateFields();
      const parsedAssertions = safeJsonParse<Array<Record<string, unknown>>>(assertionsText || '[]');
      const parsedData = safeJsonParse<Record<string, unknown>>(testDataText || '{}');
      if (!parsedAssertions.ok || !Array.isArray(parsedAssertions.data)) {
        throw new Error('断言配置必须是合法的 JSON 数组');
      }
      if (!parsedData.ok || typeof parsedData.data !== 'object') {
        throw new Error('测试数据引用必须是合法的 JSON 对象');
      }
      return testManagementApi.updateCase(projectId, testCase.id, {
        title: values.title,
        suite_id: values.suite_id ?? null,
        priority: values.priority,
        preconditions: values.preconditions ?? '',
        expected_result: values.expected_result ?? '',
        steps: steps.map(({ original, action, expected, data_ref }) => ({ ...original, action, expected, data_ref })),
        assertions: parsedAssertions.data,
        test_data: parsedData.data,
        change_note: values.change_note || '前端编辑器更新',
      });
    },
    onSuccess: () => {
      message.success('测试用例已保存并升级版本');
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
      onClose();
    },
    onError: (e) => message.error(getErrorMessage(e, '保存失败')),
  });

  const reviewMutation = useMutation({
    mutationFn: (status: 'approved' | 'rejected') =>
      testManagementApi.reviewCase(projectId, testCase!.id, {
        review_status: status,
        comment: reviewComment || (status === 'approved' ? '审核通过' : '需补充边界条件'),
      }),
    onSuccess: () => {
      message.success('审核状态已更新');
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
      onClose();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Drawer
      title={
        testCase ? (
          <Space>
            <span>用例编辑 · #{testCase.id}</span>
            <Tag>v{testCase.version}</Tag>
            <StatusTag value={testCase.review_status} />
          </Space>
        ) : (
          '用例编辑'
        )
      }
      open={Boolean(testCase)}
      onClose={onClose}
      width="min(780px, 100vw)"
      destroyOnClose
      extra={
        <Space>
          <Button onClick={onClose}>取消</Button>
          <Button type="primary" loading={saveMutation.isPending} onClick={() => saveMutation.mutate()}>
            保存新版本
          </Button>
        </Space>
      }
    >
      {testCase ? (
        <Tabs
          items={[
            {
              key: 'editor',
              label: '步骤与基本属性',
              children: (
                <Form form={form} layout="vertical" size="small">
                  <Form.Item name="title" label="用例标题" rules={[{ required: true, message: '请输入用例标题' }]}>
                    <Input />
                  </Form.Item>
                  <Space wrap size={12}>
                    <Form.Item name="suite_id" label="所属套件" style={{ width: 240 }}>
                      <Select
                        allowClear
                        placeholder="选择套件"
                        options={suites.map((s) => ({ value: s.id, label: s.name }))}
                      />
                    </Form.Item>
                    <Form.Item name="priority" label="优先级" style={{ width: 140 }}>
                      <Select options={['P0', 'P1', 'P2', 'P3'].map((v) => ({ value: v, label: v }))} />
                    </Form.Item>
                    <Form.Item name="change_note" label="版本变更说明" style={{ width: 280 }}>
                      <Input placeholder="例如：补充异常状态码断言" />
                    </Form.Item>
                  </Space>
                  <Form.Item name="preconditions" label="前置条件">
                    <Input.TextArea rows={2} placeholder="环境、账号或数据前置要求" />
                  </Form.Item>
                  <Form.Item label="测试步骤">
                    <SortableStepsEditor steps={steps} onChange={setSteps} />
                  </Form.Item>
                  <Form.Item name="expected_result" label="总体预期结果">
                    <Input.TextArea rows={2} />
                  </Form.Item>
                </Form>
              ),
            },
            {
              key: 'assertions',
              label: '断言与测试数据',
              children: (
                <Space direction="vertical" style={{ width: '100%' }} size={14}>
                  <CodeEditor
                    title="断言规则配置（JSON 数组）"
                    language="json"
                    height={200}
                    value={assertionsText}
                    onChange={setAssertionsText}
                  />
                  <CodeEditor
                    title="测试数据引用（支持 ${env.*} / ${data.*} / ${faker.*}）"
                    language="json"
                    height={200}
                    value={testDataText}
                    onChange={setTestDataText}
                  />
                </Space>
              ),
            },
            {
              key: 'diff',
              label: '版本对比与审核',
              children: (
                <Space direction="vertical" style={{ width: '100%' }} size={14}>
                  <Descriptions bordered size="small" column={2}>
                    <Descriptions.Item label="当前入库版本">v{testCase.version}</Descriptions.Item>
                    <Descriptions.Item label="保存后目标版本">v{testCase.version + 1}</Descriptions.Item>
                    <Descriptions.Item label="当前步骤数">{testCase.steps.length} 步</Descriptions.Item>
                    <Descriptions.Item label="编辑后步骤数">{steps.length} 步</Descriptions.Item>
                  </Descriptions>
                  <Input.TextArea
                    rows={3}
                    placeholder="输入用例审核意见..."
                    value={reviewComment}
                    onChange={(e) => setReviewComment(e.target.value)}
                  />
                  <Space>
                    <Button
                      type="primary"
                      icon={<CheckOutlined />}
                      loading={reviewMutation.isPending}
                      onClick={() => reviewMutation.mutate('approved')}
                    >
                      审核通过
                    </Button>
                    <Button
                      danger
                      icon={<CloseOutlined />}
                      loading={reviewMutation.isPending}
                      onClick={() => reviewMutation.mutate('rejected')}
                    >
                      驳回修改
                    </Button>
                  </Space>
                </Space>
              ),
            },
          ]}
        />
      ) : null}
    </Drawer>
  );
}
