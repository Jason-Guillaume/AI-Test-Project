/**
 * Web UI 自动化页面：页面对象库、加密登录态档案与受控结构化 Playwright 步骤执行。
 */
import { PlayCircleOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, Modal, Popconfirm, Select, Space, Table, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { WebStepsEditor } from '../components/WebStepsEditor';
import { webTestingApi } from '@/domains/web-testing/api/webTestingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { FileDropQueue, type QueuedFileItem } from '@/shared/components/FileDropQueue';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { formatDateTime, safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function WebTestingPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const returnTo = searchParams.get('returnTo');
  const [modalMode, setModalMode] = useState<'page' | 'auth' | null>(null);
  const [authFiles, setAuthFiles] = useState<QueuedFileItem[]>([]);
  const [stepsJson, setStepsJson] = useState('[]');
  const [execResult, setExecResult] = useState('');
  const [form] = Form.useForm();
  const [execForm] = Form.useForm();

  const pagesQuery = useQuery({
    queryKey: queryKeys.webTesting.pages(projectId ?? 0),
    queryFn: () => webTestingApi.listPages(projectId!),
    enabled: Boolean(projectId),
  });
  const authsQuery = useQuery({
    queryKey: queryKeys.webTesting.authProfiles(projectId ?? 0),
    queryFn: () => webTestingApi.listAuthProfiles(projectId!),
    enabled: Boolean(projectId),
  });

  const createPageMutation = useMutation({
    mutationFn: (v: { name: string; url_path: string; description?: string }) =>
      webTestingApi.createPage(projectId!, { name: v.name, url_path: v.url_path, description: v.description ?? '' }),
    onSuccess: () => {
      message.success('页面对象已创建');
      setModalMode(null);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.webTesting.pages(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const createAuthMutation = useMutation({
    mutationFn: (v: { name: string; storage_state_json: string }) => {
      const parsed = safeJsonParse<Record<string, unknown>>(v.storage_state_json || '{}');
      if (!parsed.ok) throw new Error('storage_state 必须是合法 JSON');
      return webTestingApi.createAuthProfile(projectId!, { name: v.name, storage_state: parsed.data });
    },
    onSuccess: () => {
      message.success('加密认证配置已保存');
      setModalMode(null);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.webTesting.authProfiles(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const executeMutation = useMutation({
    mutationFn: (v: { name: string; start_url: string; auth_profile_id?: number; browser: 'chromium' | 'firefox' | 'webkit' }) => {
      const parsed = safeJsonParse<Array<Record<string, unknown>>>(stepsJson || '[]');
      if (!parsed.ok || !Array.isArray(parsed.data)) throw new Error('步骤配置必须是 JSON 数组');
      return webTestingApi.execute(projectId!, {
        name: v.name,
        start_url: v.start_url,
        auth_profile_id: v.auth_profile_id ?? null,
        steps: parsed.data,
        browser: v.browser,
        headless: true,
        viewport_width: 1280,
        viewport_height: 720,
        timeout_ms: 30_000,
        max_duration_seconds: 120,
        record_trace: true,
        allow_draft_debug: false,
      });
    },
    onSuccess: (res) => {
      setExecResult(safeJsonStringify(res));
      message.success('UI 受控执行完成');
    },
    onError: (e) => message.error(getErrorMessage(e, 'UI 执行失败')),
  });

  if (!projectId) return <ProjectRequiredState />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="UI 自动化"
        subtitle="基于 Playwright 的受控结构化浏览器自动化：页面对象、加密登录态档案与白名单目标执行"
        extra={
          <Space>
            {returnTo ? <Button onClick={() => navigate(returnTo)}>返回用例</Button> : null}
            <Button icon={<PlusOutlined />} onClick={() => setModalMode('auth')}>
              导入认证态
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setModalMode('page')}>
              新建页面对象
            </Button>
          </Space>
        }
      />

      <Card size="small">
        <Tabs
          items={[
            {
              key: 'pages',
              label: `页面对象 (${pagesQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={pagesQuery.isFetching}
                  dataSource={pagesQuery.data ?? []}
                  columns={[
                    { title: '页面名称', dataIndex: 'name' },
                    { title: 'URL 路径', dataIndex: 'url_path', render: (v: string) => <Tag>{v || '/'}</Tag> },
                    { title: '描述', dataIndex: 'description', ellipsis: true },
                    { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                    {
                      title: '操作',
                      width: 85,
                      render: (_, r) => (
                        <Popconfirm
                          title="确认删除此页面对象？"
                          onConfirm={() =>
                            void webTestingApi.deletePage(projectId, r.id).then(() => {
                              message.success('页面对象已删除');
                              void queryClient.invalidateQueries({ queryKey: queryKeys.webTesting.pages(projectId) });
                            }).catch((e) => message.error(getErrorMessage(e)))
                          }
                        >
                          <Button size="small" type="link" danger>删除</Button>
                        </Popconfirm>
                      ),
                    },
                  ]}
                />
              ),
            },
            {
              key: 'auths',
              label: `加密认证配置 (${authsQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={authsQuery.isFetching}
                  dataSource={authsQuery.data ?? []}
                  columns={[
                    { title: '配置名称', dataIndex: 'name' },
                    { title: '脱敏摘要', dataIndex: 'masked_summary' },
                    { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                    {
                      title: '操作',
                      width: 85,
                      render: (_, r) => (
                        <Popconfirm
                          title="确认删除此加密认证配置？"
                          onConfirm={() =>
                            void webTestingApi.deleteAuthProfile(projectId, r.id).then(() => {
                              message.success('认证配置已删除');
                              void queryClient.invalidateQueries({ queryKey: queryKeys.webTesting.authProfiles(projectId) });
                            }).catch((e) => message.error(getErrorMessage(e)))
                          }
                        >
                          <Button size="small" type="link" danger>删除</Button>
                        </Popconfirm>
                      ),
                    },
                  ]}
                />
              ),
            },
            {
              key: 'runner',
              label: '受控步骤调试执行',
              children: (
                <Space direction="vertical" style={{ width: '100%' }} size={12}>
                  <Form form={execForm} layout="inline" onFinish={(v) => executeMutation.mutate(v)}>
                    <Form.Item name="name" initialValue="冒烟巡检" rules={[{ required: true }]}>
                      <Input placeholder="任务名称" style={{ width: 160 }} />
                    </Form.Item>
                    <Form.Item name="start_url" rules={[{ required: true, message: '请输入授权目标 URL' }]}>
                      <Input placeholder="https://target.example.com/login" style={{ width: 280 }} />
                    </Form.Item>
                    <Form.Item name="auth_profile_id">
                      <Select
                        allowClear
                        placeholder="可选：认证态"
                        style={{ width: 160 }}
                        options={(authsQuery.data ?? []).map((a) => ({ value: a.id, label: a.name }))}
                      />
                    </Form.Item>
                    <Form.Item name="browser" initialValue="chromium">
                      <Select aria-label="浏览器" options={['chromium', 'firefox', 'webkit'].map((value) => ({ value, label: value }))} />
                    </Form.Item>
                    <Button type="primary" htmlType="submit" icon={<PlayCircleOutlined />} loading={executeMutation.isPending}>
                      触发执行
                    </Button>
                  </Form>
                  <div className="atp-split-pane" style={{ gridTemplateColumns: '1fr 1fr' }}>
                    <WebStepsEditor value={stepsJson} onChange={setStepsJson} />
                    <CodeEditor title="执行结果" language="json" readOnly height={220} value={execResult || '// 触发后展示 Playwright 执行摘要'} />
                  </div>
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <Modal
        title={modalMode === 'auth' ? '导入加密认证态 (storage_state)' : '新建页面对象'}
        open={modalMode !== null}
        onCancel={() => setModalMode(null)}
        onOk={() => form.submit()}
        confirmLoading={createPageMutation.isPending || createAuthMutation.isPending}
        destroyOnHidden
      >
        {modalMode === 'page' ? (
          <Form form={form} layout="vertical" onFinish={(v) => createPageMutation.mutate(v)}>
            <Form.Item name="name" label="页面名称" rules={[{ required: true, message: '请输入名称' }]}>
              <Input placeholder="例如：订单确认页" />
            </Form.Item>
            <Form.Item name="url_path" label="相对路径" initialValue="/">
              <Input placeholder="/checkout" />
            </Form.Item>
            <Form.Item name="description" label="描述">
              <Input.TextArea rows={2} />
            </Form.Item>
          </Form>
        ) : (
          <Form form={form} layout="vertical" onFinish={(v) => createAuthMutation.mutate(v)}>
            <Form.Item name="name" label="档案名称" rules={[{ required: true, message: '请输入名称' }]}>
              <Input placeholder="例如：测试账号 Cookie 状态" />
            </Form.Item>
            <Form.Item label="上传 Playwright storage_state JSON 文件（可选）">
              <FileDropQueue
                accept=".json"
                maxSizeBytes={2 * 1024 * 1024}
                title="拖拽或选择 .json 认证态文件"
                hint="读取后自动校验 JSON 并回填至下方输入框，服务端加密落库"
                items={authFiles}
                onAddFiles={(added) => {
                  const file = added[0];
                  void file.text().then((txt) => {
                    const parsed = safeJsonParse<Record<string, unknown>>(txt);
                    if (!parsed || (!('cookies' in parsed) && !('origins' in parsed))) {
                      message.warning('未检测到 cookies/origins 字段，请确认文件内容是否为标准 Playwright storage_state');
                    }
                    form.setFieldValue('storage_state_json', txt);
                    if (!form.getFieldValue('name')) {
                      form.setFieldValue('name', file.name.replace(/\.json$/i, ''));
                    }
                    setAuthFiles([{ uid: `${file.name}-${Date.now()}`, file, status: 'done', detail: '已加载至表单' }]);
                  });
                }}
                onRemove={() => setAuthFiles([])}
              />
            </Form.Item>
            <Form.Item
              name="storage_state_json"
              label="Playwright storage_state JSON"
              initialValue='{"cookies": [], "origins": []}'
              rules={[{ required: true }]}
            >
              <Input.TextArea rows={5} />
            </Form.Item>
          </Form>
        )}
      </Modal>
    </div>
  );
}
