/**
 * 测试用例详情与编辑抽屉：支持步骤拖拽、类型/分类/标签编辑、脏数据关闭拦截、
 * 乐观锁保存（expected_version）与 409 冲突不丢草稿恢复、版本对比与用例审核。
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Drawer, Form, Input, Select, Space, Tabs, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { TestCaseDiffTab } from '@/domains/test-management/components/TestCaseDiffTab';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { TestCaseOut, TestSuiteOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { SortableStepsEditor, type EditableTestStep } from '@/shared/components/SortableStepsEditor';
import { StatusTag } from '@/shared/components/StatusTag';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

function normalizeSteps(raw: unknown[]): EditableTestStep[] {
  return raw.map((item, idx) => {
    if (typeof item === 'object' && item !== null) {
      const obj = item as Record<string, unknown>;
      return { uid: `s-${idx}-${String(obj.action ?? '')}`, original: obj, action: String(obj.action ?? obj.step ?? ''), expected: String(obj.expected ?? ''), data_ref: obj.data_ref ? String(obj.data_ref) : '' };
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
  const { message, modal } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm();
  const [steps, setSteps] = useState<EditableTestStep[]>([]);
  const [assertionsText, setAssertionsText] = useState('[]');
  const [testDataText, setTestDataText] = useState('{}');
  const [reviewComment, setReviewComment] = useState('');
  const [isDirty, setIsDirty] = useState(false);
  const [conflictMsg, setConflictMsg] = useState<string | null>(null);
  const [activeVersion, setActiveVersion] = useState<number>(1);

  useEffect(() => {
    if (!testCase) return;
    form.setFieldsValue({
      title: testCase.title,
      suite_id: testCase.suite_id ?? undefined,
      case_type: testCase.case_type,
      category: testCase.category,
      priority: testCase.priority,
      tags: testCase.tags ?? [],
      preconditions: testCase.preconditions,
      expected_result: testCase.expected_result,
      change_note: '',
    });
    setSteps(normalizeSteps(testCase.steps ?? []));
    setAssertionsText(safeJsonStringify(testCase.assertions ?? []));
    setTestDataText(safeJsonStringify(testCase.test_data ?? {}));
    setReviewComment('');
    setIsDirty(false);
    setConflictMsg(null);
    setActiveVersion(testCase.version);
  }, [testCase, form]);

  const handleRequestClose = () => {
    if (isDirty) {
      modal.confirm({
        title: '存在未保存的用例修改',
        content: '关闭抽屉将丢失当前未保存的草稿，确认放弃修改？',
        onOk: () => {
          setIsDirty(false);
          onClose();
        },
      });
      return;
    }
    onClose();
  };

  const handleReloadLatest = async () => {
    if (!testCase) return;
    await queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    setConflictMsg(null);
    setActiveVersion((v) => v + 1);
    message.info('已刷新最新列表版本，可核对后重新保存草稿');
  };

  const saveMutation = useMutation({
    mutationFn: async () => {
      if (!testCase) return;
      const values = await form.validateFields();
      const parsedAssertions = safeJsonParse<Array<Record<string, unknown>>>(assertionsText || '[]');
      const parsedData = safeJsonParse<Record<string, unknown>>(testDataText || '{}');
      if (!parsedAssertions.ok || !Array.isArray(parsedAssertions.data)) throw new Error('断言配置必须是合法的 JSON 数组');
      if (!parsedData.ok || typeof parsedData.data !== 'object') throw new Error('测试数据引用必须是合法的 JSON 对象');
      return testManagementApi.updateCase(projectId, testCase.id, {
        title: values.title, suite_id: values.suite_id ?? null, case_type: values.case_type,
        category: values.category || 'functional', priority: values.priority, tags: values.tags ?? [],
        preconditions: values.preconditions ?? '', expected_result: values.expected_result ?? '',
        steps: steps.map(({ original, action, expected, data_ref }) => ({ ...original, action, expected, data_ref })),
        assertions: parsedAssertions.data, test_data: parsedData.data,
        expected_version: activeVersion, change_note: values.change_note || '前端编辑器更新',
      });
    },
    onSuccess: () => {
      message.success('测试用例已保存并升级版本');
      setIsDirty(false);
      setConflictMsg(null);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
      onClose();
    },
    onError: (e) => {
      const msg = getErrorMessage(e, '保存失败');
      if (msg.includes('版本') || msg.includes('冲突') || msg.includes('409')) {
        setConflictMsg(`${msg}（您的草稿已保留在编辑器中，未丢失）`);
      }
      message.error(msg);
    },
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
            <Tag>v{activeVersion}</Tag>
            <StatusTag value={testCase.review_status} />
            {isDirty && <Tag color="orange">未保存</Tag>}
          </Space>
        ) : '用例编辑'
      }
      open={Boolean(testCase)}
      onClose={handleRequestClose}
      width="min(780px, 100vw)"
      destroyOnHidden
      extra={
        <Space>
          <Button onClick={handleRequestClose}>取消</Button>
          <Button type="primary" loading={saveMutation.isPending} onClick={() => saveMutation.mutate()}>
            保存新版本
          </Button>
        </Space>
      }
    >
      {conflictMsg && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message="乐观锁版本冲突"
          description={conflictMsg}
          action={<Button size="small" onClick={() => void handleReloadLatest()}>刷新版本号</Button>}
        />
      )}
      {testCase && (
        <Tabs
          items={[
            {
              key: 'editor',
              label: '步骤与基本属性',
              children: (
                <Form form={form} layout="vertical" size="small" onValuesChange={() => setIsDirty(true)}>
                  <Form.Item name="title" label="用例标题" rules={[{ required: true, message: '请输入用例标题' }]}>
                    <Input />
                  </Form.Item>
                  <Space wrap size={12}>
                    <Form.Item name="suite_id" label="所属套件" style={{ width: 200 }}>
                      <Select allowClear placeholder="选择套件" options={suites.map((s) => ({ value: s.id, label: s.name }))} />
                    </Form.Item>
                    <Form.Item name="case_type" label="用例类型" style={{ width: 120 }}>
                      <Select options={['manual', 'api', 'web', 'script', 'scenario'].map((v) => ({ value: v, label: v }))} />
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
                    <Form.Item name="change_note" label="版本变更说明" style={{ width: 220 }}>
                      <Input placeholder="例如：补充异常断言" />
                    </Form.Item>
                  </Space>
                  <Form.Item name="preconditions" label="前置条件">
                    <Input.TextArea rows={2} placeholder="环境、账号或数据前置要求" />
                  </Form.Item>
                  <Form.Item label="测试步骤">
                    <SortableStepsEditor steps={steps} onChange={(next) => { setSteps(next); setIsDirty(true); }} />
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
                <Space direction="vertical" className="atp-full-width" size={14}>
                  <CodeEditor title="断言规则配置（JSON 数组）" language="json" height={200} value={assertionsText} onChange={(v) => { setAssertionsText(v); setIsDirty(true); }} />
                  <CodeEditor title="测试数据引用（JSON 对象）" language="json" height={200} value={testDataText} onChange={(v) => { setTestDataText(v); setIsDirty(true); }} />
                </Space>
              ),
            },
            {
              key: 'diff',
              label: '版本对比与审核',
              children: (
                <TestCaseDiffTab
                  projectId={projectId}
                  testCase={testCase}
                  editedStepCount={steps.length}
                  reviewComment={reviewComment}
                  reviewLoading={reviewMutation.isPending}
                  onReviewCommentChange={setReviewComment}
                  onReview={(status) => reviewMutation.mutate(status)}
                />
              ),
            },
          ]}
        />
      )}
    </Drawer>
  );
}
