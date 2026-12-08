/**
 * 测试用例新建/编辑共用抽屉：结构化步骤、需求/测试点可选关联、脏数据关闭拦截、乐观锁保存与 409 冲突不丢草稿；
 * 编辑态额外提供执行绑定、执行历史与版本对比审核。
 */
import { RobotOutlined } from '@ant-design/icons';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Drawer, Form, Space, Tabs, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { CaseEditorFields } from '@/domains/test-management/components/CaseEditorFields';
import { CaseExecutionHistoryPanel } from '@/domains/test-management/components/CaseExecutionHistoryPanel';
import { CaseExecutionLinksPanel } from '@/domains/test-management/components/CaseExecutionLinksPanel';
import { TestCaseDiffTab } from '@/domains/test-management/components/TestCaseDiffTab';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { Schemas, TestCaseOut, TestSuiteOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import type { EditableTestStep } from '@/shared/components/SortableStepsEditor';
import { StatusTag } from '@/shared/components/StatusTag';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

export type CaseCreateDefaults = Partial<
  Pick<Schemas['TestCaseCreate'], 'suite_id' | 'requirement_id' | 'test_point_id' | 'api_definition_id' | 'case_type' | 'title'>
>;

function normalizeSteps(raw: unknown[]): EditableTestStep[] {
  return raw.map((item, idx) => {
    if (typeof item === 'object' && item !== null) {
      const obj = item as Record<string, unknown>;
      return { uid: `s-${idx}-${String(obj.action ?? '')}`, original: obj, action: String(obj.action ?? obj.step ?? ''), expected: String(obj.expected ?? ''), data_ref: obj.data_ref ? String(obj.data_ref) : '' };
    }
    return { uid: `s-${idx}`, action: String(item), expected: '' };
  });
}

interface TestCaseDetailDrawerProps {
  projectId: number;
  testCase: TestCaseOut | null;
  createDefaults?: CaseCreateDefaults | null;
  suites: TestSuiteOut[];
  onClose: () => void;
  onOpenRun?: (runId: number) => void;
}

export function TestCaseDetailDrawer({ projectId, testCase, createDefaults, suites, onClose, onOpenRun }: TestCaseDetailDrawerProps) {
  const { message, modal } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [form] = Form.useForm();
  const [steps, setSteps] = useState<EditableTestStep[]>([]);
  const [assertionsText, setAssertionsText] = useState('[]');
  const [testDataText, setTestDataText] = useState('{}');
  const [reviewComment, setReviewComment] = useState('');
  const [isDirty, setIsDirty] = useState(false);
  const [conflictMsg, setConflictMsg] = useState<string | null>(null);
  const [activeVersion, setActiveVersion] = useState<number>(1);
  const creating = !testCase && Boolean(createDefaults);
  const open = Boolean(testCase) || creating;

  useEffect(() => {
    if (!open) return;
    const src = testCase;
    form.resetFields();
    form.setFieldsValue({
      title: src?.title ?? createDefaults?.title ?? '', external_id: src?.external_id ?? undefined,
      suite_id: src?.suite_id ?? createDefaults?.suite_id ?? undefined, case_type: src?.case_type ?? createDefaults?.case_type ?? 'manual',
      category: src?.category ?? 'functional', priority: src?.priority ?? 'P2', tags: src?.tags ?? [],
      requirement_id: src?.requirement_id ?? createDefaults?.requirement_id ?? undefined,
      test_point_id: src?.test_point_id ?? createDefaults?.test_point_id ?? undefined,
      preconditions: src?.preconditions ?? '', expected_result: src?.expected_result ?? '', change_note: '',
    });
    setSteps(normalizeSteps(src?.steps ?? []));
    setAssertionsText(safeJsonStringify(src?.assertions ?? []));
    setTestDataText(safeJsonStringify(src?.test_data ?? {}));
    setReviewComment('');
    setIsDirty(false);
    setConflictMsg(null);
    setActiveVersion(src?.version ?? 1);
  }, [testCase, createDefaults, open, form]);

  const handleRequestClose = () => {
    if (!isDirty) return onClose();
    modal.confirm({
      title: '存在未保存的用例修改',
      content: '关闭抽屉将丢失当前未保存的内容，确认放弃修改？',
      onOk: () => { setIsDirty(false); onClose(); },
    });
  };

  const handleReloadLatest = async () => {
    await queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    setConflictMsg(null);
    setActiveVersion((v) => v + 1);
    message.info('已刷新最新列表版本，可核对后重新保存草稿');
  };

  const saveMutation = useMutation({
    mutationFn: async () => {
      const values = await form.validateFields();
      const parsedAssertions = safeJsonParse<Array<Record<string, unknown>>>(assertionsText || '[]');
      const parsedData = safeJsonParse<Record<string, unknown>>(testDataText || '{}');
      if (!parsedAssertions.ok || !Array.isArray(parsedAssertions.data)) throw new Error('断言配置必须是合法的 JSON 数组');
      if (!parsedData.ok || typeof parsedData.data !== 'object') throw new Error('测试数据必须是合法的 JSON 对象');
      const body = {
        title: values.title, external_id: values.external_id || null, suite_id: values.suite_id ?? null,
        case_type: values.case_type, category: values.category || 'functional', priority: values.priority, tags: values.tags ?? [],
        requirement_id: values.requirement_id ?? null, test_point_id: values.test_point_id ?? null,
        preconditions: values.preconditions ?? '', expected_result: values.expected_result ?? '',
        steps: steps.map(({ original, action, expected, data_ref }) => ({ ...original, action, expected, data_ref })),
        assertions: parsedAssertions.data, test_data: parsedData.data,
      };
      // 新建时显式不声明幂等并透传初始接口关联；编辑态不回传未编辑的 api_definition_id，避免覆盖并发绑定
      if (!testCase) {
        return testManagementApi.createCase(projectId, {
          ...body, api_definition_id: createDefaults?.api_definition_id ?? null, is_idempotent: false, sort_order: 0,
        });
      }
      return testManagementApi.updateCase(projectId, testCase.id, {
        ...body, expected_version: activeVersion, change_note: values.change_note || '前端编辑器更新',
      });
    },
    onSuccess: () => {
      message.success(testCase ? '测试用例已保存并升级版本' : '测试用例已创建');
      setIsDirty(false);
      setConflictMsg(null);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-suites-tree'] });
      onClose();
    },
    onError: (e) => {
      const msg = getErrorMessage(e, '保存失败');
      if (msg.includes('版本') || msg.includes('冲突') || msg.includes('409')) setConflictMsg(`${msg}（您的草稿已保留在编辑器中，未丢失）`);
      message.error(msg);
    },
  });

  const reviewMutation = useMutation({
    mutationFn: (status: 'approved' | 'rejected') =>
      testManagementApi.reviewCase(projectId, testCase!.id, {
        review_status: status, comment: reviewComment || (status === 'approved' ? '审核通过' : '需补充边界条件'),
      }),
    onSuccess: () => {
      message.success('审核状态已更新');
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
      onClose();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const designTabs = [
    {
      key: 'editor',
      label: '用例设计',
      children: (
        <Form form={form} layout="vertical" size="small" onValuesChange={() => setIsDirty(true)}>
          <CaseEditorFields projectId={projectId} form={form} suites={suites} steps={steps}
            onStepsChange={(next) => { setSteps(next); setIsDirty(true); }} showChangeNote={!creating} />
        </Form>
      ),
    },
    {
      key: 'assertions',
      label: '断言与测试数据',
      children: (
        <Space direction="vertical" className="atp-full-width" size={14}>
          <CodeEditor title="断言规则配置（JSON 数组）" language="json" height={200} value={assertionsText} onChange={(v) => { setAssertionsText(v); setIsDirty(true); }} />
          <CodeEditor title="测试数据（JSON 对象）" language="json" height={200} value={testDataText} onChange={(v) => { setTestDataText(v); setIsDirty(true); }} />
        </Space>
      ),
    },
  ];
  const caseTabs = testCase ? [
    { key: 'links', label: '执行绑定', children: <CaseExecutionLinksPanel projectId={projectId} caseId={testCase.id} /> },
    { key: 'history', label: '执行历史', children: <CaseExecutionHistoryPanel projectId={projectId} caseId={testCase.id} onOpenRun={onOpenRun} /> },
    {
      key: 'diff',
      label: '版本对比与审核',
      children: (
        <TestCaseDiffTab projectId={projectId} testCase={testCase} editedStepCount={steps.length} reviewComment={reviewComment}
          reviewLoading={reviewMutation.isPending} onReviewCommentChange={setReviewComment} onReview={(status) => reviewMutation.mutate(status)} />
      ),
    },
  ] : [];

  return (
    <Drawer
      title={testCase ? (
        <Space>
          <span>{testCase.external_id || `TC-${testCase.id}`}</span>
          <Tag>v{activeVersion}</Tag>
          <StatusTag value={testCase.review_status} />
          {isDirty && <Tag color="orange">未保存</Tag>}
        </Space>
      ) : '新建测试用例'}
      open={open}
      onClose={handleRequestClose}
      width="min(860px, 100vw)"
      destroyOnHidden
      extra={(
        <Space>
          {testCase && (
            <Button
              icon={<RobotOutlined />}
              onClick={() => navigate(`/workspace/ai/workbench?context_type=test_case&context_ids=${testCase.id}&recursive=0`)}
            >
              用 AI 分析
            </Button>
          )}
          <Button onClick={handleRequestClose}>取消</Button>
          <Button type="primary" loading={saveMutation.isPending} onClick={() => saveMutation.mutate()}>
            {testCase ? '保存新版本' : '创建用例'}
          </Button>
        </Space>
      )}
    >
      {conflictMsg && (
        <Alert type="warning" showIcon style={{ marginBottom: 12 }} message="乐观锁版本冲突" description={conflictMsg}
          action={<Button size="small" onClick={() => void handleReloadLatest()}>刷新版本号</Button>} />
      )}
      {open ? <Tabs items={[...designTabs, ...caseTabs]} /> : null}
    </Drawer>
  );
}
