/**
 * 系统管理后台 - Skill 管理页面（ARTEX 风格卡片/列表双视图 + 本地技能扫描导入 + Markdown 详情抽屉）。
 */
import { SyncOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Descriptions, Select, Space, Tabs, Tag } from 'antd';
import { useMemo } from 'react';
import { adminAiApi } from '@/domains/admin-ai/api/adminAiApi';
import { AiResourceDetail, useAiResourceSelection } from '../components/AiResourceDetail';
import { AiAssetCatalogView, type AiCatalogItem } from '@/domains/admin-ai/components/AiAssetCatalogView';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { AgentSkillOut } from '@/shared/api/types';
import { MarkdownViewer } from '@/shared/components/MarkdownViewer';
import { PageHeader } from '@/shared/components/PageHeader';
import { StatusTag } from '@/shared/components/StatusTag';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

type SkillRow = AgentSkillOut & AiCatalogItem;

export function SkillsManagementPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projects, projectId, setProjectId } = useWorkspace();
  const activePid = projectId ?? projects[0]?.id ?? 0;

  const skillsQuery = useQuery({
    queryKey: queryKeys.admin.skills(activePid),
    queryFn: () => adminAiApi.listSkills(activePid),
    enabled: Boolean(activePid),
  });

  const importMutation = useMutation({
    mutationFn: () => adminAiApi.importLocalSkills(activePid),
    onSuccess: () => {
      message.success('已从仓库 skills/ 目录同步最新 SKILL.md');
      void queryClient.invalidateQueries({ queryKey: queryKeys.admin.skills(activePid) });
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

  if (open) return (
    <AiResourceDetail title={inspectSkill ? `Skill 详情 · ${inspectSkill.name} (v${inspectSkill.version})` : 'Skill 详情'} loading={skillsQuery.isFetching} onBack={() => setInspectSkill(null)}>
        {inspectSkill ? (
          <Tabs
            items={[
              {
                key: 'doc',
                label: '能力规范 (SKILL.md)',
                children: <MarkdownViewer content={inspectSkill.markdown_content} />,
              },
              {
                key: 'meta',
                label: '基础元数据',
                children: (
                  <Descriptions bordered size="small" column={1}>
                    <Descriptions.Item label="Slug">{inspectSkill.slug}</Descriptions.Item>
                    <Descriptions.Item label="版本">v{inspectSkill.version}</Descriptions.Item>
                    <Descriptions.Item label="来源">{inspectSkill.source}</Descriptions.Item>
                    <Descriptions.Item label="标签">
                      <Space wrap>{inspectSkill.tags.map((t) => <Tag key={t}>{t}</Tag>)}</Space>
                    </Descriptions.Item>
                  </Descriptions>
                ),
              },
            ]}
          />
        ) : null}
    </AiResourceDetail>
  );

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="Skill 管理"
        subtitle="集中管理测试方法论与专业领域 Skill 规范文档，支持一键从仓库同步与版本查看"
        extra={
          <Space>
            <Select
              size="small"
              style={{ width: 220 }}
              value={activePid || undefined}
              onChange={setProjectId}
              options={projects.map((p) => ({ value: p.id, label: `${p.name} (${p.key})` }))}
            />
            <Button
              type="primary"
              icon={<SyncOutlined />}
              loading={importMutation.isPending}
              onClick={() => importMutation.mutate()}
            >
              导入本地 Skills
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
        columns={[
          { title: '技能名称', dataIndex: 'name' },
          { title: 'Slug', dataIndex: 'slug', width: 160, render: (v: string) => <Tag>{v}</Tag> },
          { title: '版本', dataIndex: 'version', width: 85, render: (v: string) => `v${v}` },
          { title: '来源', dataIndex: 'source', width: 110 },
          { title: '状态', dataIndex: 'status', width: 90, render: (v: string) => <StatusTag value={v} /> },
          {
            title: '操作',
            width: 90,
            render: (_, r) => (
              <Button size="small" type="link" onClick={() => setInspectSkill(r)}>
                查看规范
              </Button>
            ),
          },
        ]}
      />

    </div>
  );
}
