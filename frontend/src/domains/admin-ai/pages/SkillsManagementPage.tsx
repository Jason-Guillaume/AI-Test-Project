/**
 * 系统管理后台 - Skill 全生命周期治理页：
 * 支持新建/编辑 SKILL.md（Monaco Markdown）、查看资源文件清单与脚本禁执行标记、导入本地技能及版本回滚。
 */
import { EditOutlined, HistoryOutlined, PlusOutlined, SafetyCertificateOutlined, SyncOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Descriptions, Select, Space, Table, Tabs, Tag } from 'antd';
import { useMemo, useState } from 'react';
import { adminAiApi, type AgentSkillPayload } from '../api/adminAiApi';
import { AiAssetCatalogView, type AiCatalogItem } from '../components/AiAssetCatalogView';
import { AiResourceDetail, useAiResourceSelection } from '../components/AiResourceDetail';
import { ConfigRevisionsDrawer } from '../components/ConfigRevisionsDrawer';
import { SkillEditorModal } from '../components/SkillEditorModal';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { AgentSkillOut } from '@/shared/api/types';
import { MarkdownViewer } from '@/shared/components/MarkdownViewer';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatBytes } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

type SkillRow = AgentSkillOut & AiCatalogItem;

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
  const [editingSkill, setEditingSkill] = useState<AgentSkillOut | null>(null);
  const [revisionSkill, setRevisionSkill] = useState<AgentSkillOut | null>(null);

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

  const importMutation = useMutation({
    mutationFn: () => adminAiApi.importLocalSkills(activePid),
    onSuccess: () => {
      message.success('已从仓库 skills/ 目录同步最新 SKILL.md');
      refreshSkills();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const catalogItems = useMemo<SkillRow[]>(
    () =>
      (skillsQuery.data ?? []).map((s) => ({
        ...s,
        title: s.name,
        subtitle: s.slug,
        description: s.description,
        status: s.enabled ? 'enabled' : 'disabled',
        version: s.version,
        tags: s.tags,
        meta: `来源：${s.source}`,
      })),
    [skillsQuery.data],
  );

  const { open, resource: inspectSkill, select: setInspectSkill } = useAiResourceSelection(catalogItems);
  const resourceFiles = useMemo(() => extractResourceFiles(inspectSkill?.resources_json), [inspectSkill]);

  return (
    <>
      {open ? (
        <AiResourceDetail
          title={inspectSkill ? `Skill 详情 · ${inspectSkill.name} (v${inspectSkill.version})` : 'Skill 详情'}
          loading={skillsQuery.isFetching}
          onBack={() => setInspectSkill(null)}
        >
          {inspectSkill ? (
            <Space direction="vertical" className="atp-full-width" size={12}>
              <Space wrap>
                <Button size="small" type="primary" icon={<EditOutlined />} onClick={() => { setEditingSkill(inspectSkill); setEditorOpen(true); }}>
                  编辑 SKILL.md
                </Button>
                <Button size="small" icon={<HistoryOutlined />} onClick={() => setRevisionSkill(inspectSkill)}>
                  历史版本与回滚
                </Button>
                <Tag icon={<SafetyCertificateOutlined />} color="green">
                  脚本强制禁执行 (scripts_executable=false)
                </Tag>
              </Space>
              <Tabs
                items={[
                  {
                    key: 'doc',
                    label: '能力规范 (SKILL.md)',
                    children: <MarkdownViewer content={inspectSkill.markdown_content} />,
                  },
                  {
                    key: 'resources',
                    label: `资源文件清单 (${resourceFiles.length})`,
                    children: (
                      <Space direction="vertical" className="atp-full-width" size={10}>
                        <Alert
                          type="info"
                          showIcon
                          message="安全红线：Skill 附带的脚本文件仅登记只读元数据（executable=false），绝不自动获得执行权限。"
                        />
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
                              {
                                title: '文件类型',
                                width: 120,
                                render: (_, r) => (r.is_script ? <Tag color="orange">脚本文件</Tag> : <Tag color="blue">参考文档</Tag>),
                              },
                              {
                                title: '执行权限标记',
                                width: 170,
                                render: () => <Tag color="red">禁止自动执行 (false)</Tag>,
                              },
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
            subtitle="集中治理文件型 Skill 规范（SKILL.md）、资源清单、版本回滚与仓库同步"
            extra={
              <Space>
                <Select
                  size="small"
                  style={{ width: 220 }}
                  value={activePid || undefined}
                  onChange={setProjectId}
                  options={projects.map((p) => ({ value: p.id, label: `${p.name} (${p.key})` }))}
                />
                <Button icon={<SyncOutlined />} loading={importMutation.isPending} onClick={() => importMutation.mutate()}>
                  导入本地 Skills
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
            onInspect={setInspectSkill}
            renderCardActions={(item) => (
              <Button size="small" type="link" icon={<EditOutlined />} onClick={() => { setEditingSkill(item); setEditorOpen(true); }}>
                编辑
              </Button>
            )}
            columns={[
              { title: '技能名称', dataIndex: 'name' },
              { title: 'Slug', dataIndex: 'slug', width: 150, render: (v: string) => <Tag>{v}</Tag> },
              { title: '版本', dataIndex: 'version', width: 85, render: (v: string) => `v${v}` },
              { title: '来源', dataIndex: 'source', width: 120, ellipsis: true },
              { title: '状态', dataIndex: 'status', width: 85, render: (v: string) => <StatusTag value={v} /> },
              {
                title: '操作',
                width: 210,
                render: (_, r) => (
                  <Space size={2}>
                    <Button size="small" type="link" onClick={() => setInspectSkill(r)}>详情</Button>
                    <Button size="small" type="link" icon={<EditOutlined />} onClick={() => { setEditingSkill(r); setEditorOpen(true); }}>编辑</Button>
                    <Button size="small" type="link" icon={<HistoryOutlined />} onClick={() => setRevisionSkill(r)}>版本</Button>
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
      <ConfigRevisionsDrawer
        open={Boolean(revisionSkill)}
        title={`Skill 版本历史 · ${revisionSkill?.name ?? ''}`}
        queryKey={['project', activePid, 'skill-revisions', revisionSkill?.id]}
        fetchRevisions={() => adminAiApi.listSkillRevisions(activePid, revisionSkill!.id)}
        onRollback={(ver) => adminAiApi.rollbackSkill(activePid, revisionSkill!.id, ver)}
        onSuccessRefresh={refreshSkills}
        onClose={() => setRevisionSkill(null)}
      />
    </>
  );
}
