/**
 * 测试资产新建弹窗：支持新建测试用例、新建测试套件及 AI 辅助生成待审核草稿入库。
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { App, Button, Form, Input, Modal, Select, Space, Table } from 'antd';
import { useState } from 'react';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';

export type TestAssetCreateMode = 'case' | 'suite' | 'ai' | null;

interface CreateCaseFormValues {
  title: string;
  case_type: 'manual' | 'api' | 'web' | 'script' | 'scenario';
  priority: 'P0' | 'P1' | 'P2' | 'P3';
  suite_id?: number;
  preconditions?: string;
}

interface CreateSuiteFormValues {
  name: string;
  execution_mode?: 'serial' | 'parallel';
  description?: string;
}

interface TestAssetCreateModalProps {
  projectId: number;
  selectedSuiteId?: number;
  mode: TestAssetCreateMode;
  onClose: () => void;
}

export function TestAssetCreateModal({
  projectId,
  selectedSuiteId,
  mode,
  onClose,
}: TestAssetCreateModalProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [aiDrafts, setAiDrafts] = useState<Array<Record<string, unknown>>>([]);
  const [form] = Form.useForm();

  const handleClose = () => {
    setAiDrafts([]);
    form.resetFields();
    onClose();
  };

  const createCaseMutation = useMutation({
    mutationFn: (v: CreateCaseFormValues) =>
      testManagementApi.createCase(projectId, {
        title: v.title,
        category: 'functional',
        case_type: v.case_type,
        priority: v.priority,
        suite_id: v.suite_id ?? selectedSuiteId ?? null,
        preconditions: v.preconditions ?? '',
        expected_result: '',
        is_idempotent: true,
        sort_order: 0,
      }),
    onSuccess: () => {
      message.success('测试用例已创建');
      handleClose();
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const createSuiteMutation = useMutation({
    mutationFn: (v: CreateSuiteFormValues) =>
      testManagementApi.createSuite(projectId, {
        name: v.name,
        execution_mode: v.execution_mode ?? 'serial',
        description: v.description ?? '',
        max_concurrency: 2,
        sort_order: 0,
      }),
    onSuccess: () => {
      message.success('测试套件已创建');
      handleClose();
      void queryClient.invalidateQueries({ queryKey: queryKeys.testManagement.suites(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const draftAiMutation = useMutation({
    mutationFn: (reqText: string) => testManagementApi.draftAiCases(projectId, reqText),
    onSuccess: (res: { drafts?: Array<Record<string, unknown>> }) => {
      setAiDrafts(res.drafts ?? []);
      message.success(`已生成 ${res.drafts?.length ?? 0} 条用例草稿，请审核后入库`);
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const commitAiMutation = useMutation({
    mutationFn: () => testManagementApi.commitAiCases(projectId, selectedSuiteId ?? null, aiDrafts),
    onSuccess: () => {
      message.success('已将审核通过的草稿正式入库');
      handleClose();
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Modal
      title={mode === 'suite' ? '新建测试套件' : mode === 'ai' ? 'AI 辅助生成用例草稿' : '新建测试用例'}
      open={mode !== null}
      onCancel={handleClose}
      onOk={() => {
        if (mode === 'ai') {
          if (aiDrafts.length > 0) commitAiMutation.mutate();
          return;
        }
        form.submit();
      }}
      okText={mode === 'ai' ? '确认草稿入库' : '确认创建'}
      okButtonProps={{ disabled: mode === 'ai' && aiDrafts.length === 0 }}
      confirmLoading={createCaseMutation.isPending || createSuiteMutation.isPending || commitAiMutation.isPending}
      destroyOnHidden
    >
      {mode === 'case' ? (
        <Form form={form} layout="vertical" onFinish={(v) => createCaseMutation.mutate(v)}>
          <Form.Item name="title" label="用例标题" rules={[{ required: true, message: '请输入标题' }]}>
            <Input placeholder="例如：订单提交接口幂等性校验" />
          </Form.Item>
          <Form.Item name="case_type" label="用例类型" initialValue="api">
            <Select
              options={[
                { value: 'api', label: '接口用例' },
                { value: 'manual', label: '手工功能用例' },
                { value: 'web', label: 'UI 用例' },
                { value: 'scenario', label: '场景用例' },
                { value: 'script', label: '脚本用例' },
              ]}
            />
          </Form.Item>
          <Form.Item name="priority" label="优先级" initialValue="P1">
            <Select options={['P0', 'P1', 'P2', 'P3'].map((v) => ({ value: v, label: v }))} />
          </Form.Item>
          <Form.Item name="preconditions" label="前置条件">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      ) : mode === 'suite' ? (
        <Form form={form} layout="vertical" onFinish={(v) => createSuiteMutation.mutate(v)}>
          <Form.Item name="name" label="套件名称" rules={[{ required: true, message: '请输入套件名' }]}>
            <Input placeholder="例如：核心交易回归套件" />
          </Form.Item>
          <Form.Item name="execution_mode" label="执行模式" initialValue="serial">
            <Select options={[{ value: 'serial', label: '串行执行' }, { value: 'parallel', label: '并发执行' }]} />
          </Form.Item>
          <Form.Item name="description" label="描述">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      ) : (
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          <Form layout="vertical" onFinish={(v: { req: string }) => draftAiMutation.mutate(v.req)}>
            <Form.Item name="req" label="需求或接口说明" rules={[{ required: true, message: '请输入需求描述' }]}>
              <Input.TextArea rows={3} placeholder="输入需求描述，AI 将拆解并生成待审核草稿（不会直接写入正式用例库）" />
            </Form.Item>
            <Button type="primary" htmlType="submit" loading={draftAiMutation.isPending}>
              生成待审核草稿
            </Button>
          </Form>
          {aiDrafts.length > 0 ? (
            <Table
              size="small"
              pagination={false}
              rowKey={(_, idx) => String(idx)}
              dataSource={aiDrafts}
              columns={[
                { title: '草稿标题', dataIndex: 'title' },
                { title: '优先级', dataIndex: 'priority', width: 70 },
              ]}
            />
          ) : null}
        </Space>
      )}
    </Modal>
  );
}
