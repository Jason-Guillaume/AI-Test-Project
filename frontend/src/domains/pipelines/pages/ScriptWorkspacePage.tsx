/**
 * 自动化脚本多文件 Monaco 工作区：支持本地项目切换、文件树浏览、全文搜索、
 * 多标签代码编辑、SHA-256 乐观锁原子保存、重命名/删除、版本对比回滚、受控运行及 SuperAgent 协作。
 */
import {
  DeleteOutlined,
  DownloadOutlined,
  EditOutlined,
  HistoryOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  ReloadOutlined,
  RobotOutlined,
  SaveOutlined,
  UploadOutlined,
} from '@ant-design/icons';
import { Button, Card, Input, Modal, Popconfirm, Select, Space, Tabs, Tag, Typography, Upload } from 'antd';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { detectScriptLanguage } from '../api/scriptWorkspaceApi';
import { ScriptFileActionModal, ScriptFileTreePanel } from '../components/ScriptFileTreePanel';
import { ScriptHistoryDrawer } from '../components/ScriptHistoryDrawer';
import { ScriptRunResultPanel } from '../components/ScriptRunResultPanel';
import { useScriptDraftGuards } from '../hooks/useScriptDraftGuards';
import { useScriptWorkspace } from '../hooks/useScriptWorkspace';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { PageHeader } from '@/shared/components/PageHeader';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { usePageContext, useRegisterPageContext } from '@/shared/context/PageContext';
import { downloadBlob } from '@/shared/lib/fileDownload';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function ScriptWorkspacePage() {
  const { projectId } = useWorkspace();
  if (!projectId) return <ProjectRequiredState />;
  return <ScriptWorkspaceBody projectId={projectId} />;
}

function ScriptWorkspaceBody({ projectId }: { projectId: number }) {
  const { setPanelOpen } = usePageContext();
  const [searchText, setSearchText] = useState('');
  const [modalMode, setModalMode] = useState<'create' | 'rename' | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);

  const ws = useScriptWorkspace(projectId);
  const { activeTab, activePath, localProjectId } = ws;
  const guards = useScriptDraftGuards({
    localProjectId,
    tabs: ws.tabs,
    files: ws.filesQuery.data ?? [],
    onSwitchProject: ws.setSelectedLocalId,
    onSave: (p) => ws.saveMutation.mutate(p),
    onSaveAsync: (p) => ws.saveMutation.mutateAsync(p),
  });

  useRegisterPageContext(
    {
      resource_type: 'script',
      resource_ids: localProjectId ? [localProjectId] : [],
      selected_resource_ids: localProjectId ? [localProjectId] : [],
      resource_revision: activeTab?.sha256 ?? null,
      allowed_actions: ['read', 'edit', 'run'],
      context_reference: activePath ?? '',
      summary: activePath ? `当前脚本文件：${activePath}（r${activeTab?.revision ?? 0}）` : '自动化脚本工作区',
    },
    [localProjectId, activePath, activeTab?.sha256, activeTab?.revision],
  );

  if (ws.localProjectsQuery.isPending) return <LoadingState tip="正在加载本地项目列表..." />;
  if (ws.localProjectsQuery.isError) {
    return <ErrorState error={ws.localProjectsQuery.error} onRetry={ws.localProjectsQuery.refetch} />;
  }

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="自动化脚本工作区"
        subtitle="基于授权本地项目的真实多文件 Monaco 编辑器，支持 SHA-256 乐观锁保存、版本对比回滚与受控运行"
        extra={
          <Space wrap>
            <Select
              size="small"
              style={{ width: 190 }}
              placeholder="选择本地项目"
              value={localProjectId || undefined}
              onChange={guards.handleSelectLocalProject}
              options={ws.localProjects.map((lp) => ({ value: lp.id, label: lp.name }))}
            />
            <Input.Search
              size="small"
              allowClear
              placeholder="全文搜索脚本..."
              style={{ width: 180 }}
              value={searchText}
              onChange={(e) => {
                setSearchText(e.target.value);
                if (!e.target.value.trim()) ws.setSearchMatches(null);
              }}
              onSearch={(kw) => {
                if (kw.trim() && localProjectId) ws.searchMutation.mutate(kw.trim());
                else ws.setSearchMatches(null);
              }}
            />
            <Button size="small" icon={<PlusOutlined />} disabled={!localProjectId} onClick={() => setModalMode('create')}>
              新建文件
            </Button>
            <Upload
              showUploadList={false}
              accept=".py,.ts,.tsx,.js,.json,.yaml,.yml,.sh,.txt,.md,.ini,.cfg,.toml"
              disabled={!localProjectId}
              beforeUpload={guards.handleUploadScript}
            >
              <Button size="small" icon={<UploadOutlined />} disabled={!localProjectId}>
                上传脚本
              </Button>
            </Upload>
            <Button
              size="small"
              icon={<DownloadOutlined />}
              disabled={!activeTab}
              onClick={() => {
                if (!activeTab) return;
                const name = activeTab.path.split('/').pop() || 'script.txt';
                downloadBlob(new Blob([activeTab.content], { type: 'text/plain;charset=utf-8' }), name);
              }}
            >
              下载
            </Button>
            <Button
              size="small"
              type="primary"
              icon={<SaveOutlined />}
              disabled={!activeTab}
              loading={ws.saveMutation.isPending}
              onClick={() =>
                activeTab &&
                ws.saveMutation.mutate({
                  rel_path: activeTab.path,
                  content: activeTab.content,
                  expected_sha256: activeTab.sha256,
                })
              }
            >
              保存{ws.isDirty ? ' *' : ''}
            </Button>
            <Button size="small" icon={<EditOutlined />} disabled={!activeTab} onClick={() => setModalMode('rename')}>
              重命名
            </Button>
            <Popconfirm
              title={`确认删除脚本 ${activeTab?.path ?? ''}？`}
              onConfirm={() => activeTab && ws.deleteMutation.mutate(activeTab.path)}
              disabled={!activeTab}
            >
              <Button size="small" danger icon={<DeleteOutlined />} disabled={!activeTab} loading={ws.deleteMutation.isPending}>
                删除
              </Button>
            </Popconfirm>
            <Button size="small" icon={<HistoryOutlined />} disabled={!activeTab} onClick={() => setHistoryOpen(true)}>
              版本与 Diff
            </Button>
            <Button
              size="small"
              type="primary"
              ghost
              icon={<PlayCircleOutlined />}
              disabled={!activeTab}
              loading={ws.runMutation.isPending}
              onClick={() => activeTab && ws.runMutation.mutate(activeTab.path)}
            >
              运行脚本
            </Button>
            <Button size="small" icon={<RobotOutlined />} onClick={() => setPanelOpen(true)}>
              SuperAgent 协作
            </Button>
          </Space>
        }
      />

      {ws.localProjects.length === 0 ? (
        <Card size="small">
          <EmptyState
            description="当前项目尚未配置授权本地项目目录，请先在「本地流水线」中添加本地项目。"
            action={<Link to="/workspace/pipelines"><Button type="primary">前往本地流水线</Button></Link>}
          />
        </Card>
      ) : (
        <SplitWorkspace sizes={[24, 76]} minimums={[18, 50]} label="调整脚本文件树与编辑器宽度" storageKey="atp-script-ws">
          <ScriptFileTreePanel
            nodes={ws.filesQuery.data ?? []}
            loading={ws.filesQuery.isFetching}
            activePath={activePath}
            searchQuery={searchText}
            searchMatches={ws.searchMatches}
            searching={ws.searchMutation.isPending}
            onClearSearch={() => {
              ws.setSearchMatches(null);
              setSearchText('');
            }}
            onSelectFile={(path) => void ws.openFile(path)}
          />
          <Space direction="vertical" className="atp-full-width" size={12}>
            <Card size="small" styles={{ body: { padding: 10 } }}>
              {ws.tabs.length === 0 ? (
                <EmptyState description="从左侧文件树选择脚本文件开始编辑，或点击「新建文件」创建测试脚本。" />
              ) : (
                <>
                  <Tabs
                    type="editable-card"
                    hideAdd
                    size="small"
                    activeKey={activePath ?? undefined}
                    onChange={ws.setActivePath}
                    onEdit={(key, action) => action === 'remove' && ws.closeTab(String(key))}
                    tabBarExtraContent={
                      activeTab ? (
                        <Space size={6}>
                          <Tag style={{ margin: 0 }}>r{activeTab.revision}</Tag>
                          <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                            {activeTab.sha256 ? activeTab.sha256.slice(0, 8) : '未落盘'}
                          </Typography.Text>
                          <Button size="small" type="text" icon={<ReloadOutlined />} onClick={() => void ws.openFile(activeTab.path, true)}>
                            刷新
                          </Button>
                        </Space>
                      ) : null
                    }
                    items={ws.tabs.map((t) => ({
                      key: t.path,
                      label: `${t.path.split('/').pop() ?? t.path}${t.content !== t.savedContent ? ' *' : ''}`,
                    }))}
                  />
                  {activeTab ? (
                    <CodeEditor
                      title={activeTab.path}
                      language={detectScriptLanguage(activeTab.path)}
                      height={360}
                      value={activeTab.content}
                      onChange={ws.updateActiveContent}
                    />
                  ) : null}
                </>
              )}
            </Card>
            <ScriptRunResultPanel running={ws.runMutation.isPending} result={ws.lastRun} relPath={activePath} />
          </Space>
        </SplitWorkspace>
      )}

      <ScriptFileActionModal
        mode={modalMode}
        initialPath={activeTab?.path}
        loading={ws.saveMutation.isPending || ws.renameMutation.isPending}
        onCancel={() => setModalMode(null)}
        onSubmit={(targetPath) => {
          if (modalMode === 'rename' && activeTab) {
            ws.renameMutation.mutate({ oldPath: activeTab.path, newPath: targetPath }, { onSuccess: () => setModalMode(null) });
          } else if (modalMode === 'create') {
            ws.saveMutation.mutate(
              { rel_path: targetPath, content: '', expected_sha256: null, note: '新建脚本文件' },
              { onSuccess: () => setModalMode(null) },
            );
          }
        }}
      />

      <ScriptHistoryDrawer
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        projectId={projectId}
        localProjectId={localProjectId}
        relPath={activePath}
        onRolledBack={(saved) => void ws.openFile(saved.rel_path, true)}
      />

      <Modal
        open={guards.switchProjectTarget !== null}
        title="切换本地项目前存在未保存的脚本修改"
        onCancel={guards.cancelSwitchProject}
        footer={[
          <Button key="cancel" onClick={guards.cancelSwitchProject}>取消</Button>,
          <Button key="discard" danger onClick={guards.handleDiscardAndSwitchProject}>放弃修改</Button>,
          <Button key="save" type="primary" loading={guards.savingBeforeSwitch} onClick={() => void guards.handleSaveAndSwitchProject()}>
            保存并切换
          </Button>,
        ]}
      >
        <Typography.Text>
          当前有 {guards.dirtyTabs.length} 个脚本标签页存在未保存内容（{guards.dirtyTabs.map((t) => t.path).join('、')}），请选择处理方式。
        </Typography.Text>
      </Modal>
    </div>
  );
}
