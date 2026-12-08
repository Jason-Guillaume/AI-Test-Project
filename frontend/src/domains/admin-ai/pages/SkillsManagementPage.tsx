/**
 * 系统管理后台 - Skill 全生命周期治理页：支持在线编辑、浏览器包导入预览、导出、发布不可变版本、引用用量与安全删除。
 */
import {
  BarChartOutlined,
  CloudDownloadOutlined,
  CloudUploadOutlined,
  DeleteOutlined,
  EditOutlined,
  HistoryOutlined,
  PlusOutlined,
  SafetyCertificateOutlined,
  SyncOutlined,
} from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Descriptions, Select, Space, Table, Tabs, Tag, Tooltip } from 'antd';
import { useMemo, useState } from 'react';
import { adminAiApi, type AgentSkillPayload } from '../api/adminAiApi';
import { AiAssetCatalogView, type AiCatalogItem } from '../components/AiAssetCatalogView';
import { AiResourceDetail, useAiResourceSelection } from '../components/AiResourceDetail';
import { ConfigRevisionsDrawer } from '../components/ConfigRevisionsDrawer';
import { SkillDeleteModal } from '../components/SkillDeleteModal';
import { SkillEditorModal } from '../components/SkillEditorModal';
import { SkillImportModal } from '../components/SkillImportModal';
import { SkillReferencesDrawer } from '../components/SkillReferencesDrawer';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { AgentSkillOut } from '@/shared/api/types';
import { MarkdownViewer } from '@/shared/components/MarkdownViewer';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatBytes, safeJsonStringify } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

interface SkillCatalogRow extends AiCatalogItem {
  skill: AgentSkillOut;
}

interface SkillResourceFile {
  path: string;
  size_bytes?: number;
  is_script?: boolean;
  executable?: boolean;
}

function extractResourceFiles(resourcesJson: Record<string, unknown> | undefined): SkillResourceFile[] {
  const raw = resourcesJson?.files;
  if (!Array.isArray(raw)) return [];
  return raw.filter((item): item is SkillResourceFile => Boolean(item && typeof item === 'object' && 'path' in item));
}

export function SkillsManagementPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projects, projectId, setProjectId } = useWorkspace();
  const activePid = projectId ?? projects[0]?.id ?? 0;

  const [editorOpen, setEditorOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [editingSkill, setEditingSkill] = useState<AgentSkillOut | null>(null);
  const [revisionSkill, setRevisionSkill] = useState<AgentSkillOut | null>(null);
  const [refsSkill, setRefsSkill] = useState<AgentSkillOut | null>(null);
  const [deleteSkillTarget, setDeleteSkillTarget] = useState<AgentSkillOut | null>(null);

  const skillsQuery = useQuery({
    queryKey: queryKeys.admin.skills(activePid),
    queryFn: () => adminAiApi.listSkills(activePid),
    enabled: Boolean(activePid),
  });

  const refreshSkills = () => void queryClient.invalidateQueries({ queryKey: queryKeys.admin.skills(activePid) });

  const saveMutation = useMutation({
    mutationFn: (payload: AgentSkillPayload & { slug: string }) =>
      editingSkill ? adminAiApi.updateSkill(activePid, editingSkill.id, payload) : adminAiApi.createSkill(activePid, payload),
    onSuccess: () => {
      message.success(editingSkill ? 'Skill 规范已更新' : 'Skill 已创建');
      setEditorOpen(false);
      setEditingSkill(null);
      refreshSkills();
    },
    onError: (err) => message.error(getErrorMessage(err, '保存 Skill 失败')),
  });

  const syncLocalMutation = useMutation({
    mutationFn: () => adminAiApi.importLocalSkills(activePid),
    onSuccess: () => {
      message.success('已从服务端本地仓库 skills/ 目录同步最新 SKILL.md');
      refreshSkills();
    },
    onError: (e) => message.error(getErrorMessage(e, '从服务端本地目录同步失败')),
  });

  const exportMutation = useMutation({
    mutationFn: () => adminAiApi.exportSkillsBundle(activePid),
    onSuccess: (bundle) => {
      const blob = new Blob([safeJsonStringify(bundle)], { type: 'application/json;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `skills-bundle-project-${activePid}.json`;
      a.click();
      URL.revokeObjectURL(url);
      message.success('Skill 包已导出');
    },
    onError: (e) => message.error(getErrorMessage(e, '导出 Skill 包失败')),
  });

  const catalogItems = useMemo<SkillCatalogRow[]>(
    () =>
      (skillsQuery.data ?? []).map((s) => ({
        id: s.id,
        title: s.name,
        subtitle: s.slug,
        description: s.description,
        status: s.enabled ? 'enabled' : 'disabled',
        version: s.version,
        tags: s.tags,
        meta: `来源：${s.source}`,
        skill: s,
      })),
    [skillsQuery.data],
  );

  const { open, resource: inspectRow, select: setInspectRow } = useAiResourceSelection(catalogItems);
  const inspectSkill = inspectRow?.skill;
  const resourceFiles = useMemo(() => extractResourceFiles(inspectSkill?.resources_json), [inspectSkill]);

  return (
    <>
      {open ? (
        <AiResourceDetail
          title={inspectSkill ? `Skill 详情 · ${inspectSkill.name} (v${inspectSkill.version})` : 'Skill 详情'}
          loading={skillsQuery.isFetching}
          onBack={() => setInspectRow(null)}
        >
          {inspectSkill ? (
            <Space direction="vertical" className="atp-full-width" size={12}>
              <Space wrap>
                <Button size="small" type="primary" icon={<EditOutlined />} onClick={() => { setEditingSkill(inspectSkill); setEditorOpen(true); }}>
                  编辑 SKILL.md
                </Button>
                <Button size="small" icon={<HistoryOutlined />} onClick={() => setRevisionSkill(inspectSkill)}>
                  版本发布与回滚
                </Button>
                <Button size="small" icon={<BarChartOutlined />} onClick={() => setRefsSkill(inspectSkill)}>
                  引用与用量
                </Button>
                <Button size="small" danger icon={<DeleteOutlined />} onClick={() => setDeleteSkillTarget(inspectSkill)}>
                  删除
                </Button>
                <Tag icon={<SafetyCertificateOutlined />} color="green">脚本强制禁执行 (scripts_executable=false)</Tag>
              </Space>
              <Tabs
                items={[
                  { key: 'doc', label: '能力规范 (SKILL.md)', children: <MarkdownViewer content={inspectSkill.markdown_content} /> },
                  {
                    key: 'resources',
                    label: `资源文件清单 (${resourceFiles.length})`,
                    children: (
                      <Space direction="vertical" className="atp-full-width" size={10}>
                        <Alert type="info" showIcon message="安全红线：Skill 附带的脚本文件仅登记只读元数据（executable=false），绝不自动获得执行权限。" />
                        {resourceFiles.length === 0 ? (
                          <EmptyState description="当前 Skill 未附带额外资源文件" />
                        ) : (
                          <Table<SkillResourceFile>
                            size="small"
                            rowKey="path"
                            pagination={false}
                            dataSource={resourceFiles}
                            columns={[
                              { title: '相对路径', dataIndex: 'path' },
                              { title: '大小', dataIndex: 'size_bytes', width: 110, render: (v?: number) => formatBytes(v) },
                              { title: '文件类型', width: 120, render: (_, r) => (r.is_script ? <Tag color="orange">脚本文件</Tag> : <Tag color="blue">参考文档</Tag>) },
                              { title: '执行权限标记', width: 170, render: () => <Tag color="red">禁止自动执行 (false)</Tag> },
                            ]}
                          />
                        )}
                      </Space>
                    ),
                  },
                  {
                    key: 'meta',
                    label: '基础元数据',
                    children: (
                      <Descriptions bordered size="small" column={2}>
                        <Descriptions.Item label="Slug">{inspectSkill.slug}</Descriptions.Item>
                        <Descriptions.Item label="版本">v{inspectSkill.version}</Descriptions.Item>
                        <Descriptions.Item label="来源">{inspectSkill.source}</Descriptions.Item>
                        <Descriptions.Item label="允许角色">
                          <Space wrap>{(inspectSkill.allowed_roles ?? []).map((r) => <Tag key={r}>{r}</Tag>)}</Space>
                        </Descriptions.Item>
                        <Descriptions.Item label="标签" span={2}>
                          <Space wrap>{inspectSkill.tags.map((t) => <Tag key={t}>{t}</Tag>)}</Space>
                        </Descriptions.Item>
                      </Descriptions>
                    ),
                  },
                ]}
              />
            </Space>
          ) : null}
        </AiResourceDetail>
      ) : (
        <div className="atp-page-shell">
          <PageHeader
            title="Skill 管理"
            subtitle="集中治理 Skill 规范、浏览器包校验导入/导出、版本发布与实际调用追踪"
            extra={
              <Space wrap>
                <Select size="small" style={{ width: 220 }} value={activePid || undefined} onChange={setProjectId} options={projects.map((p) => ({ value: p.id, label: `${p.name} (${p.key})` }))} />
                <Tooltip title="仅从服务端后端所在仓库的 skills/*/SKILL.md 同步；如需从本地电脑上传请使用「导入 Skill 包」">
                  <Button icon={<SyncOutlined />} loading={syncLocalMutation.isPending} onClick={() => syncLocalMutation.mutate()}>
                    从服务端本地目录同步
                  </Button>
                </Tooltip>
                <Button icon={<CloudUploadOutlined />} onClick={() => setImportOpen(true)}>
                  导入 Skill 包
                </Button>
                <Button icon={<CloudDownloadOutlined />} loading={exportMutation.isPending} onClick={() => exportMutation.mutate()}>
                  导出 Skill 包
                </Button>
                <Button type="primary" icon={<PlusOutlined />} onClick={() => { setEditingSkill(null); setEditorOpen(true); }}>
                  新建 Skill
                </Button>
              </Space>
            }
          />
          <AiAssetCatalogView
            items={catalogItems}
            loading={skillsQuery.isFetching}
            error={skillsQuery.error}
            onRetry={skillsQuery.refetch}
            onInspect={setInspectRow}
            renderCardActions={(row) => (
              <Space size={2}>
                <Button size="small" type="link" icon={<BarChartOutlined />} onClick={() => setRefsSkill(row.skill)}>用量</Button>
                <Button size="small" type="link" icon={<EditOutlined />} onClick={() => { setEditingSkill(row.skill); setEditorOpen(true); }}>编辑</Button>
              </Space>
            )}
            columns={[
              { title: '技能名称', dataIndex: 'title' },
              { title: 'Slug', width: 150, render: (_, r) => <Tag>{r.skill.slug}</Tag> },
              { title: '版本', width: 80, render: (_, r) => `v${r.skill.version}` },
              { title: '来源', width: 120, ellipsis: true, render: (_, r) => r.skill.source },
              { title: '状态', dataIndex: 'status', width: 85, render: (v: string) => <StatusTag value={v} /> },
              {
                title: '操作',
                width: 280,
                render: (_, r) => (
                  <Space size={2} wrap>
                    <Button size="small" type="link" onClick={() => setInspectRow(r)}>详情</Button>
                    <Button size="small" type="link" icon={<EditOutlined />} onClick={() => { setEditingSkill(r.skill); setEditorOpen(true); }}>编辑</Button>
                    <Button size="small" type="link" icon={<HistoryOutlined />} onClick={() => setRevisionSkill(r.skill)}>版本</Button>
                    <Button size="small" type="link" icon={<BarChartOutlined />} onClick={() => setRefsSkill(r.skill)}>引用</Button>
                    <Button size="small" type="link" danger icon={<DeleteOutlined />} onClick={() => setDeleteSkillTarget(r.skill)}>删除</Button>
                  </Space>
                ),
              },
            ]}
          />
        </div>
      )}

      <SkillEditorModal
        open={editorOpen}
        editingSkill={editingSkill}
        loading={saveMutation.isPending}
        onCancel={() => { setEditorOpen(false); setEditingSkill(null); }}
        onSubmit={(payload) => saveMutation.mutate(payload)}
      />
      <SkillImportModal open={importOpen} projectId={activePid} onClose={() => setImportOpen(false)} onImported={refreshSkills} />
      <SkillReferencesDrawer projectId={activePid} skill={refsSkill} onClose={() => setRefsSkill(null)} />
      <SkillDeleteModal projectId={activePid} skill={deleteSkillTarget} onClose={() => setDeleteSkillTarget(null)} onDeleted={refreshSkills} />
      <ConfigRevisionsDrawer
        open={Boolean(revisionSkill)}
        title={`Skill 版本历史 · ${revisionSkill?.name ?? ''}`}
        queryKey={['project', activePid, 'skill-revisions', revisionSkill?.id]}
        fetchRevisions={() => adminAiApi.listSkillRevisions(activePid, revisionSkill!.id)}
        onPublish={(note) => adminAiApi.publishSkillRevision(activePid, revisionSkill!.id, note)}
        onRollback={(ver) => adminAiApi.rollbackSkill(activePid, revisionSkill!.id, ver)}
        onSuccessRefresh={refreshSkills}
        onClose={() => setRevisionSkill(null)}
      />
    </>
  );
}
