/**
 * 测试资产管理页面：左侧套件树形目录 + 右侧测试用例列表、批量操作、Excel 导入导出与 AI 草稿生成闭环。
 */
import {
  DownloadOutlined,
  FolderAddOutlined,
  PlusOutlined,
  RobotOutlined,
  UploadOutlined,
} from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  App,
  Button,
  Card,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Table,
  Tag,
  Tree,
  Upload,
} from 'antd';
import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { TestCaseDetailDrawer } from '@/domains/test-management/components/TestCaseDetailDrawer';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { TestCaseOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function TestAssetsPage() {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [selectedSuiteId, setSelectedSuiteId] = useState<number | undefined>(undefined);
  const [keyword, setKeyword] = useState('');
  const [reviewFilter, setReviewFilter] = useState<string | undefined>(undefined);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [editingCase, setEditingCase] = useState<TestCaseOut | null>(null);
  const [createModal, setCreateModal] = useState<'case' | 'suite' | 'ai' | null>(null);
  const [aiDrafts, setAiDrafts] = useState<Array<Record<string, unknown>>>([]);
  const [form] = Form.useForm();

  const suitesQuery = useQuery({
    queryKey: queryKeys.testManagement.suites(projectId ?? 0),
    queryFn: () => testManagementApi.listSuites(projectId!),
    enabled: Boolean(projectId),
  });

  const casesQuery = useQuery({
    queryKey: queryKeys.testManagement.cases(projectId ?? 0, {
      suite_id: selectedSuiteId,
      keyword,
      review_status: reviewFilter,
    }),
    queryFn: () =>
      testManagementApi.listCases(projectId!, {
        page: 1,
        page_size: 100,
        suite_id: selectedSuiteId,
        keyword: keyword || undefined,
        review_status: reviewFilter,
      }),
    enabled: Boolean(projectId),
  });

  const createCaseMutation = useMutation({
    mutationFn: (v: {
      title: string;
      case_type: 'manual' | 'api' | 'web' | 'script' | 'scenario';
      priority: 'P0' | 'P1' | 'P2' | 'P3';
      suite_id?: number;
      preconditions?: string;
    }) =>
      testManagementApi.createCase(projectId!, {
        title: v.title,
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
      setCreateModal(null);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const createSuiteMutation = useMutation({
    mutationFn: (v: { name: string; execution_mode?: 'serial' | 'parallel'; description?: string }) =>
      testManagementApi.createSuite(projectId!, {
        name: v.name,
        execution_mode: v.execution_mode ?? 'serial',
        description: v.description ?? '',
        max_concurrency: 2,
        sort_order: 0,
      }),
    onSuccess: () => {
      message.success('测试套件已创建');
      setCreateModal(null);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.testManagement.suites(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const batchDeleteMutation = useMutation({
    mutationFn: () => testManagementApi.batchDeleteCases(projectId!, selectedIds),
    onSuccess: () => {
      message.success(`已归档 ${selectedIds.length} 条用例到回收站`);
      setSelectedIds([]);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const draftAiMutation = useMutation({
    mutationFn: (reqText: string) => testManagementApi.draftAiCases(projectId!, reqText),
    onSuccess: (res: { drafts?: Array<Record<string, unknown>> }) => {
      setAiDrafts(res.drafts ?? []);
      message.success(`已生成 ${res.drafts?.length ?? 0} 条用例草稿，请审核后入库`);
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const commitAiMutation = useMutation({
    mutationFn: () => testManagementApi.commitAiCases(projectId!, selectedSuiteId ?? null, aiDrafts),
    onSuccess: () => {
      message.success('已将审核通过的草稿正式入库');
      setAiDrafts([]);
      setCreateModal(null);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const treeData = useMemo(() => {
    const suites = suitesQuery.data ?? [];
    return [
      {
        title: '全部测试资产',
        key: 'all',
        children: suites.map((s) => ({
          title: `${s.name} (${s.execution_mode})`,
          key: String(s.id),
        })),
      },
    ];
  }, [suitesQuery.data]);

  if (!projectId) return <ProjectRequiredState onGoProjects={() => navigate('/workspace/projects')} />;
  if (casesQuery.isPending) return <LoadingState tip="正在加载测试资产..." />;
  if (casesQuery.isError) return <ErrorState error={casesQuery.error} onRetry={casesQuery.refetch} />;

  const handleExport = async () => {
    try {
      const blob = await testManagementApi.exportCasesExcel(projectId);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `test-cases-project-${projectId}.xlsx`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      message.error(getErrorMessage(e, '导出失败'));
    }
  };

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="测试资产"
        subtitle="树形套件目录管理、拖拽步骤编辑、断言与数据引用、审核流转、批量操作及 AI 辅助草稿入库"
        extra={
          <Space size={8} wrap>
            <Button icon={<FolderAddOutlined />} onClick={() => setCreateModal('suite')}>
              新建套件
            </Button>
            <Button icon={<RobotOutlined />} onClick={() => setCreateModal('ai')}>
              AI 生成草稿
            </Button>
            <Upload
              showUploadList={false}
              accept=".xlsx,.xls"
              beforeUpload={(file) => {
                void testManagementApi
                  .importCasesExcel(projectId, file)
                  .then(() => {
                    message.success('Excel 导入成功');
                    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
                  })
                  .catch((e) => message.error(getErrorMessage(e, '导入失败')));
                return false;
              }}
            >
              <Button icon={<UploadOutlined />}>导入 Excel</Button>
            </Upload>
            <Button icon={<DownloadOutlined />} onClick={() => void handleExport()}>
              导出 Excel
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateModal('case')}>
              新建用例
            </Button>
          </Space>
        }
      />

      <div className="atp-split-pane" style={{ gridTemplateColumns: '240px 1fr' }}>
        <Card size="small" title="测试套件目录">
          <Tree
            defaultExpandAll
            selectedKeys={[selectedSuiteId ? String(selectedSuiteId) : 'all']}
            treeData={treeData}
            onSelect={(keys) => {
              const key = String(keys[0] ?? 'all');
              setSelectedSuiteId(key === 'all' ? undefined : Number(key));
            }}
          />
        </Card>

        <Card size="small">
          <div className="atp-toolbar">
            <Space wrap>
              <Input.Search
                allowClear
                placeholder="搜索用例标题"
                style={{ width: 220 }}
                onSearch={setKeyword}
              />
              <Select
                allowClear
                placeholder="审核状态"
                style={{ width: 130 }}
                value={reviewFilter}
                onChange={setReviewFilter}
                options={[
                  { value: 'draft', label: '草稿' },
                  { value: 'pending', label: '待审核' },
                  { value: 'approved', label: '已通过' },
                  { value: 'rejected', label: '已驳回' },
                ]}
              />
            </Space>
            {selectedIds.length > 0 ? (
              <Space>
                <Tag color="blue">已选 {selectedIds.length} 项</Tag>
                <Button
                  size="small"
                  onClick={() =>
                    void testManagementApi
                      .batchUpdateCases(projectId, { case_ids: selectedIds, review_status: 'approved' })
                      .then(() => {
                        message.success('已批量审核通过');
                        setSelectedIds([]);
                        void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
                      })
                  }
                >
                  批量通过
                </Button>
                <Popconfirm title="确认批量归档选中用例？" onConfirm={() => batchDeleteMutation.mutate()}>
                  <Button size="small" danger loading={batchDeleteMutation.isPending}>
                    批量归档
                  </Button>
                </Popconfirm>
              </Space>
            ) : null}
          </div>

          <Table
            size="small"
            rowKey="id"
            loading={casesQuery.isFetching}
            dataSource={casesQuery.data.items}
            rowSelection={{
              selectedRowKeys: selectedIds,
              onChange: (keys) => setSelectedIds(keys as number[]),
            }}
            columns={[
              { title: '用例标题', dataIndex: 'title', ellipsis: true },
              { title: '类型', dataIndex: 'case_type', width: 90, render: (v: string) => <Tag>{v}</Tag> },
              { title: '优先级', dataIndex: 'priority', width: 80, render: (v: string) => <StatusTag value={v} /> },
              { title: '审核状态', dataIndex: 'review_status', width: 95, render: (v: string) => <StatusTag value={v} /> },
              { title: '版本', dataIndex: 'version', width: 65, render: (v: number) => `v${v}` },
              { title: '更新时间', dataIndex: 'updated_at', width: 155, render: (v: string) => formatDateTime(v) },
              {
                title: '操作',
                width: 140,
                render: (_, r) => (
                  <Space size={4}>
                    <Button size="small" type="link" onClick={() => setEditingCase(r)}>
                      编辑/审核
                    </Button>
                    <Popconfirm
                      title="确认归档该用例到回收站？"
                      onConfirm={() =>
                        void testManagementApi.archiveCase(projectId, r.id).then(() => {
                          message.success('已移入回收站');
                          void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
                        })
                      }
                    >
                      <Button size="small" type="link" danger>
                        归档
                      </Button>
                    </Popconfirm>
                  </Space>
                ),
              },
            ]}
          />
        </Card>
      </div>

      <Modal
        title={createModal === 'suite' ? '新建测试套件' : createModal === 'ai' ? 'AI 辅助生成用例草稿' : '新建测试用例'}
        open={createModal !== null}
        onCancel={() => {
          setCreateModal(null);
          setAiDrafts([]);
        }}
        onOk={() => {
          if (createModal === 'ai') {
            if (aiDrafts.length > 0) commitAiMutation.mutate();
            return;
          }
          form.submit();
        }}
        okText={createModal === 'ai' ? '确认草稿入库' : '确认创建'}
        okButtonProps={{ disabled: createModal === 'ai' && aiDrafts.length === 0 }}
        confirmLoading={createCaseMutation.isPending || createSuiteMutation.isPending || commitAiMutation.isPending}
        destroyOnClose
      >
        {createModal === 'case' ? (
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
        ) : createModal === 'suite' ? (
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

      <TestCaseDetailDrawer
        projectId={projectId}
        testCase={editingCase}
        suites={suitesQuery.data ?? []}
        onClose={() => setEditingCase(null)}
      />
    </div>
  );
}
