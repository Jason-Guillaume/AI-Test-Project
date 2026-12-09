/**
 * Web UI 自动化页面：
 * 持久化 UI 自动化资产库、页面对象库、加密登录态档案与受控结构化 Playwright 步骤执行。
 */
import { CopyOutlined, DeleteOutlined, EditOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Popconfirm, Space, Table, Tabs, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { WebAssetsTab } from '../components/WebAssetsTab';
import { WebAuthProfileModal } from '../components/WebAuthProfileModal';
import { WebPageCloneModal, WebPageFormModal } from '../components/WebPageObjectModals';
import { WebRunnerTab, type WebRunnerFormValues } from '../components/WebRunnerTab';
import { webTestingApi, type WebUiAssetOut } from '@/domains/web-testing/api/webTestingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { WebAuthProfileOut, WebPageObjectOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { formatDateTime, safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function WebTestingPage() {
  const { message, modal } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const returnTo = searchParams.get('returnTo');

  const [activeTab, setActiveTab] = useState('assets');
  const [selectedAsset, setSelectedAsset] = useState<WebUiAssetOut | null>(null);
  const [pageModalOpen, setPageModalOpen] = useState(false);
  const [editingPage, setEditingPage] = useState<WebPageObjectOut | null>(null);
  const [cloneTarget, setCloneTarget] = useState<WebPageObjectOut | null>(null);
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [editingAuth, setEditingAuth] = useState<WebAuthProfileOut | null>(null);
  const [deletingPageId, setDeletingPageId] = useState<number | null>(null);
  const [deletingAuthId, setDeletingAuthId] = useState<number | null>(null);
  const [stepsJson, setStepsJson] = useState('[]');
  const [savedStepsJson, setSavedStepsJson] = useState('[]');
  const [execResult, setExecResult] = useState('');

  const isStepsDirty = stepsJson !== savedStepsJson;

  useEffect(() => {
    if (!isStepsDirty) return;
    const handleBeforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', handleBeforeUnload);
    return () => window.removeEventListener('beforeunload', handleBeforeUnload);
  }, [isStepsDirty]);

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

  const deletePageMutation = useMutation({
    mutationFn: (pageId: number) => { setDeletingPageId(pageId); return webTestingApi.deletePage(projectId!, pageId); },
    onSuccess: () => { message.success('页面对象已删除'); void queryClient.invalidateQueries({ queryKey: queryKeys.webTesting.pages(projectId!) }); },
    onError: (e) => message.error(getErrorMessage(e)),
    onSettled: () => setDeletingPageId(null),
  });

  const deleteAuthMutation = useMutation({
    mutationFn: (profileId: number) => { setDeletingAuthId(profileId); return webTestingApi.deleteAuthProfile(projectId!, profileId); },
    onSuccess: () => { message.success('认证配置已删除'); void queryClient.invalidateQueries({ queryKey: queryKeys.webTesting.authProfiles(projectId!) }); },
    onError: (e) => message.error(getErrorMessage(e)),
    onSettled: () => setDeletingAuthId(null),
  });

  const saveRunnerAssetMutation = useMutation({
    mutationFn: (v: WebRunnerFormValues) => {
      const parsed = safeJsonParse<Array<Record<string, unknown>>>(stepsJson || '[]');
      if (!parsed.ok || !Array.isArray(parsed.data)) throw new Error('步骤配置必须是 JSON 数组');
      if (selectedAsset) {
        return webTestingApi.updateAsset(projectId!, selectedAsset.id, {
          name: v.name?.trim() || selectedAsset.name,
          start_url: v.start_url?.trim() || selectedAsset.start_url,
          auth_profile_id: v.auth_profile_id ?? null,
          steps_json: parsed.data,
          expected_version: selectedAsset.version,
        });
      }
      return webTestingApi.createAsset(projectId!, {
        name: v.name?.trim() || `UI资产-${Date.now()}`,
        description: '',
        start_url: v.start_url?.trim() || '',
        auth_profile_id: v.auth_profile_id ?? null,
        steps_json: parsed.data,
      });
    },
    onSuccess: (saved) => {
      setSelectedAsset(saved);
      const serialized = safeJsonStringify(saved.steps_json ?? [], 2);
      setStepsJson(serialized);
      setSavedStepsJson(serialized);
      message.success(`UI 资产「${saved.name}」已持久化保存（v${saved.version}）`);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'web-assets'] });
    },
    onError: (e) => message.error(getErrorMessage(e, '保存资产失败')),
  });

  const executeMutation = useMutation({
    mutationFn: (v: WebRunnerFormValues) => {
      const parsed = safeJsonParse<Array<Record<string, unknown>>>(stepsJson || '[]');
      if (!parsed.ok || !Array.isArray(parsed.data)) throw new Error('步骤配置必须是 JSON 数组');
      return webTestingApi.execute(projectId!, {
        name: v.name,
        asset_id: v.asset_id ?? selectedAsset?.id ?? null,
        start_url: v.start_url,
        environment_id: v.environment_id ?? null,
        auth_profile_id: v.auth_profile_id ?? null,
        test_data: v.data_template_id ? { data_template_id: v.data_template_id } : undefined,
        steps: parsed.data,
        browser: v.browser,
        headless: true,
        viewport_width: 1280,
        viewport_height: 720,
        timeout_ms: 30_000,
        max_duration_seconds: 120,
        record_trace: v.record_trace ?? true,
        allow_draft_debug: !selectedAsset,
      });
    },
    onSuccess: (res) => {
      setSavedStepsJson(stepsJson);
      setExecResult(safeJsonStringify(res));
      message.success(`UI 受控执行完成（Run #${res.id}）`);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'web-testing', 'runtime'] });
      if (selectedAsset) {
        void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'web-assets', selectedAsset.id, 'runs'] });
      }
    },
    onError: (e) => message.error(getErrorMessage(e, 'UI 执行失败')),
  });

  const handleLoadIntoRunner = (asset: WebUiAssetOut | null) => {
    setSelectedAsset(asset);
    const serialized = asset ? safeJsonStringify(asset.steps_json ?? [], 2) : '[]';
    setStepsJson(serialized);
    setSavedStepsJson(serialized);
    if (asset) setActiveTab('runner');
  };

  const handleTabChange = (nextKey: string) => {
    if (activeTab === 'runner' && isStepsDirty && nextKey !== 'runner') {
      modal.confirm({
        title: '步骤配置存在未保存修改',
        content: '当前测试步骤尚未保存为持久资产，确认离开执行页签吗？',
        okText: '确认切换', cancelText: '留在本页',
        onOk: () => setActiveTab(nextKey),
      });
      return;
    }
    setActiveTab(nextKey);
  };

  if (!projectId) return <ProjectRequiredState />;

  const renderPagesContent = () => {
    if (pagesQuery.isPending) return <LoadingState tip="正在加载页面对象..." />;
    if (pagesQuery.isError) return <ErrorState error={pagesQuery.error} onRetry={pagesQuery.refetch} />;
    if (!pagesQuery.data?.length) {
      return <EmptyState description="暂无页面对象" action={<Button type="primary" icon={<PlusOutlined />} onClick={() => { setEditingPage(null); setPageModalOpen(true); }}>新建页面对象</Button>} />;
    }
    return (
      <Table
        size="small" rowKey="id" loading={pagesQuery.isFetching} dataSource={pagesQuery.data}
        columns={[
          { title: '页面名称', dataIndex: 'name' },
          { title: 'URL 路径', dataIndex: 'url_path', render: (v: string) => <Tag>{v || '/'}</Tag> },
          { title: '定位器数', width: 95, render: (_, r) => <Tag>{Object.keys(r.locators ?? {}).length}</Tag> },
          { title: '描述', dataIndex: 'description', ellipsis: true },
          { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
          {
            title: '操作', width: 190,
            render: (_, r) => (
              <Space size={4}>
                <Button size="small" type="link" icon={<EditOutlined />} onClick={() => { setEditingPage(r); setPageModalOpen(true); }}>编辑</Button>
                <Button size="small" type="link" icon={<CopyOutlined />} onClick={() => setCloneTarget(r)}>克隆</Button>
                <Popconfirm title="确认删除此页面对象？" onConfirm={() => deletePageMutation.mutate(r.id)}>
                  <Button size="small" type="link" danger icon={<DeleteOutlined />} loading={deletePageMutation.isPending && deletingPageId === r.id}>删除</Button>
                </Popconfirm>
              </Space>
            ),
          },
        ]}
      />
    );
  };

  const renderAuthsContent = () => {
    if (authsQuery.isPending) return <LoadingState tip="正在加载认证配置..." />;
    if (authsQuery.isError) return <ErrorState error={authsQuery.error} onRetry={authsQuery.refetch} />;
    if (!authsQuery.data?.length) {
      return <EmptyState description="暂无加密认证配置" action={<Button icon={<PlusOutlined />} onClick={() => { setEditingAuth(null); setAuthModalOpen(true); }}>导入认证态</Button>} />;
    }
    return (
      <Table
        size="small" rowKey="id" loading={authsQuery.isFetching} dataSource={authsQuery.data}
        columns={[
          { title: '配置名称', dataIndex: 'name' },
          { title: '脱敏摘要', dataIndex: 'masked_summary' },
          { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
          {
            title: '操作', width: 145,
            render: (_, r) => (
              <Space size={4}>
                <Button size="small" type="link" icon={<EditOutlined />} onClick={() => { setEditingAuth(r); setAuthModalOpen(true); }}>编辑</Button>
                <Popconfirm title="确认删除此加密认证配置？" onConfirm={() => deleteAuthMutation.mutate(r.id)}>
                  <Button size="small" type="link" danger icon={<DeleteOutlined />} loading={deleteAuthMutation.isPending && deletingAuthId === r.id}>删除</Button>
                </Popconfirm>
              </Space>
            ),
          },
        ]}
      />
    );
  };

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="UI 自动化"
        subtitle="持久化 Playwright UI 自动化资产库、页面对象、加密登录态与统一证据执行"
        extra={
          <Space>
            {returnTo ? <Button onClick={() => navigate(returnTo)}>返回用例</Button> : null}
            <Button icon={<PlusOutlined />} onClick={() => { setEditingAuth(null); setAuthModalOpen(true); }}>导入认证态</Button>
            <Button icon={<PlusOutlined />} onClick={() => { setEditingPage(null); setPageModalOpen(true); }}>新建页面对象</Button>
          </Space>
        }
      />

      <Card size="small">
        <Tabs
          activeKey={activeTab}
          onChange={handleTabChange}
          items={[
            {
              key: 'assets',
              label: 'UI 自动化资产',
              children: (
                <WebAssetsTab
                  projectId={projectId}
                  pageObjects={pagesQuery.data ?? []}
                  authProfiles={authsQuery.data ?? []}
                  onLoadIntoRunner={handleLoadIntoRunner}
                />
              ),
            },
            {
              key: 'runner',
              label: <Space size={6}><span>执行与调试</span>{isStepsDirty ? <Tag color="warning">未保存</Tag> : null}</Space>,
              children: (
                <WebRunnerTab
                  projectId={projectId}
                  selectedAsset={selectedAsset}
                  pageObjects={pagesQuery.data ?? []}
                  authProfiles={authsQuery.data ?? []}
                  stepsJson={stepsJson}
                  isStepsDirty={isStepsDirty}
                  execResult={execResult}
                  isExecuting={executeMutation.isPending}
                  isSavingAsset={saveRunnerAssetMutation.isPending}
                  onSelectAsset={handleLoadIntoRunner}
                  onStepsChange={setStepsJson}
                  onResetSteps={() => setStepsJson(savedStepsJson)}
                  onSaveAsAsset={(v) => saveRunnerAssetMutation.mutate(v)}
                  onExecute={(v) => executeMutation.mutate(v)}
                />
              ),
            },
            { key: 'pages', label: `页面对象 (${pagesQuery.data?.length ?? 0})`, children: renderPagesContent() },
            { key: 'auths', label: `加密认证配置 (${authsQuery.data?.length ?? 0})`, children: renderAuthsContent() },
          ]}
        />
      </Card>

      <WebPageFormModal open={pageModalOpen} projectId={projectId} editingPage={editingPage} onCancel={() => { setPageModalOpen(false); setEditingPage(null); }} onSuccess={() => void queryClient.invalidateQueries({ queryKey: queryKeys.webTesting.pages(projectId) })} />
      <WebPageCloneModal projectId={projectId} cloneTarget={cloneTarget} onCancel={() => setCloneTarget(null)} onSuccess={() => void queryClient.invalidateQueries({ queryKey: queryKeys.webTesting.pages(projectId) })} />
      <WebAuthProfileModal open={authModalOpen} projectId={projectId} editingProfile={editingAuth} onCancel={() => { setAuthModalOpen(false); setEditingAuth(null); }} onSuccess={() => void queryClient.invalidateQueries({ queryKey: queryKeys.webTesting.authProfiles(projectId) })} />
    </div>
  );
}
