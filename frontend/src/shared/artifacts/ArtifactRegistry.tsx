/**
 * 统一产物类型注册中心（ArtifactRegistry）与通用 ArtifactRenderer：
 * 覆盖全部 14 种平台业务产物类型，保证从业务工作区与 AI 工作台打开一致的强类型编辑器。
 */
import { Checkbox, Form, Input, Select, Space, Table, Tag, Typography } from 'antd';
import { CodeEditor, type SupportedCodeLanguage } from '@/shared/components/CodeEditor';
import { MarkdownViewer } from '@/shared/components/MarkdownViewer';
import { CaseDraftDetails } from './CaseDraftDetails';
import { DomainDraftEditor, supportsDomainEditor } from './DomainDraftEditors';

export type ArtifactTypeKey =
  | 'requirement'
  | 'test_point'
  | 'test_case'
  | 'api_definition'
  | 'api_request'
  | 'scenario_flow'
  | 'web_step'
  | 'script'
  | 'data_template'
  | 'mock_rule'
  | 'pipeline'
  | 'defect'
  | 'report'
  | 'markdown';

export interface ArtifactTypeMeta {
  type: ArtifactTypeKey;
  label: string;
  businessRoute: string;
  editorMode: 'structured_list' | 'code' | 'markdown' | 'json';
  codeLanguage?: SupportedCodeLanguage;
}

export const ARTIFACT_REGISTRY: Record<ArtifactTypeKey, ArtifactTypeMeta> = {
  requirement: { type: 'requirement', label: '需求文档', businessRoute: '/workspace/requirements', editorMode: 'structured_list' },
  test_point: { type: 'test_point', label: '测试点', businessRoute: '/workspace/requirements', editorMode: 'structured_list' },
  test_case: { type: 'test_case', label: '测试用例', businessRoute: '/workspace/test-cases', editorMode: 'structured_list' },
  api_definition: { type: 'api_definition', label: '接口定义', businessRoute: '/workspace/api-management', editorMode: 'json', codeLanguage: 'json' },
  api_request: { type: 'api_request', label: '接口请求', businessRoute: '/workspace/api-testing', editorMode: 'json', codeLanguage: 'json' },
  scenario_flow: { type: 'scenario_flow', label: '业务场景', businessRoute: '/workspace/scenarios', editorMode: 'json', codeLanguage: 'json' },
  web_step: { type: 'web_step', label: 'Web UI 步骤', businessRoute: '/workspace/web-testing', editorMode: 'structured_list' },
  script: { type: 'script', label: '自动化脚本', businessRoute: '/workspace/scripts', editorMode: 'code', codeLanguage: 'python' },
  data_template: { type: 'data_template', label: '数据模板', businessRoute: '/workspace/data-factory', editorMode: 'json', codeLanguage: 'json' },
  mock_rule: { type: 'mock_rule', label: 'Mock 规则', businessRoute: '/workspace/mocking', editorMode: 'json', codeLanguage: 'json' },
  pipeline: { type: 'pipeline', label: '本地流水线', businessRoute: '/workspace/pipelines', editorMode: 'json', codeLanguage: 'yaml' },
  defect: { type: 'defect', label: '缺陷草稿', businessRoute: '/workspace/defects', editorMode: 'structured_list' },
  report: { type: 'report', label: '测试报告', businessRoute: '/workspace/reports', editorMode: 'markdown', codeLanguage: 'markdown' },
  markdown: { type: 'markdown', label: 'Markdown 分析', businessRoute: '/workspace/ai/workbench', editorMode: 'markdown', codeLanguage: 'markdown' },
};

export function getArtifactMeta(type: string): ArtifactTypeMeta {
  return ARTIFACT_REGISTRY[type as ArtifactTypeKey] ?? ARTIFACT_REGISTRY.markdown;
}

export interface ArtifactRendererProps {
  artifactType: string;
  content: Record<string, unknown>;
  readOnly?: boolean;
  selectedItemIds?: string[];
  lockedItemIds?: string[];
  onSelectItemIds?: (ids: string[]) => void;
  onChange?: (next: Record<string, unknown>) => void;
}

function itemIdentity(item: StructuredDraftItem, index: number): string {
  return String(item.item_id ?? item.id ?? item.key ?? item.code ?? `idx_${index}`);
}

interface StructuredDraftItem {
  item_id?: string;
  id?: string | number;
  title?: string;
  category?: string;
  priority?: string;
  precondition?: string;
  expected_result?: string;
  [key: string]: unknown;
}

export function ArtifactRenderer({
  artifactType,
  content,
  readOnly = false,
  selectedItemIds = [],
  lockedItemIds = [],
  onSelectItemIds,
  onChange,
}: ArtifactRendererProps) {
  const meta = getArtifactMeta(artifactType);
  const locked = new Set(lockedItemIds);

  const items = Array.isArray(content.items) ? (content.items as StructuredDraftItem[]) : null;
  const rowLocked = (row: StructuredDraftItem, index: number) => readOnly || locked.has(itemIdentity(row, index));
  if (items && supportsDomainEditor(artifactType)) {
    return <DomainDraftEditor artifactType={artifactType} content={content} items={items} readOnly={readOnly} lockedItemIds={lockedItemIds} onChange={onChange} />;
  }
  if (meta.editorMode === 'code') {
    const selectedIndex = items?.findIndex((item, index) => itemIdentity(item, index) === selectedItemIds[0]) ?? -1;
    const itemIndex = selectedIndex >= 0 ? selectedIndex : 0;
    const item = items?.[itemIndex] ?? content;
    const code = String(item.code ?? item.content ?? '');
    const path = String(item.rel_path ?? item.path ?? 'script.py');
    return (
      <CodeEditor
        title={path}
        language={meta.codeLanguage ?? 'python'}
        value={code}
        height={320}
        readOnly={readOnly}
        onChange={(next) => onChange?.(
          items?.length
            ? { ...content, items: items.map((entry, index) => index === itemIndex ? { ...entry, code: next } : entry) }
            : { ...content, code: next },
        )}
      />
    );
  }

  if (meta.editorMode === 'markdown') {
    const text = String(content.markdown ?? content.summary ?? content.content ?? '');
    if (readOnly) return <MarkdownViewer content={text || '暂无内容'} />;
    return (
      <CodeEditor
        title={meta.label}
        language="markdown"
        value={text}
        height={280}
        onChange={(next) => onChange?.({ ...content, markdown: next })}
      />
    );
  }

  if (meta.editorMode === 'structured_list' && items) {
    const updateItem = (idx: number, patch: Partial<StructuredDraftItem>) => {
      const nextItems = items.map((item, i) => (i === idx ? { ...item, ...patch } : item));
      onChange?.({ ...content, items: nextItems });
    };
    return (
      <Table<StructuredDraftItem>
        size="small"
        rowKey={(row) => itemIdentity(row, items.indexOf(row))}
        pagination={false}
        dataSource={items}
        expandable={artifactType === 'test_case' ? {
          expandedRowRender: (row, index) => rowLocked(row, index) ? null : <CaseDraftDetails item={row} onChange={(patch) => updateItem(index, patch)} />,
        } : undefined}
        columns={[
          ...(onSelectItemIds
            ? [{
              title: '选入',
              key: 'select',
              width: 56,
              render: (_: unknown, row: StructuredDraftItem, index: number) => {
                const id = itemIdentity(row, index);
                const checked = selectedItemIds.includes(id);
                return (
                  <Checkbox
                    checked={checked}
                    aria-label={`选择 ${row.title ?? id}`}
                    onChange={(e) => {
                      const next = e.target.checked
                        ? Array.from(new Set([...selectedItemIds, id]))
                        : selectedItemIds.filter((x) => x !== id);
                      onSelectItemIds(next);
                    }}
                  />
                );
              },
            }]
            : []),
          {
            title: '标题 / 名称',
            dataIndex: 'title',
            render: (val: string, row: StructuredDraftItem, idx: number) => rowLocked(row, idx)
              ? <Typography.Text strong>{val}</Typography.Text>
              : <Input size="small" value={val ?? ''} onChange={(e) => updateItem(idx, { title: e.target.value })} />,
          },
          {
            title: '分类',
            dataIndex: 'category',
            width: 100,
            render: (val: string) => <Tag>{val || meta.label}</Tag>,
          },
          {
            title: '优先级',
            dataIndex: 'priority',
            width: 96,
            render: (val: string, row: StructuredDraftItem, idx: number) => rowLocked(row, idx)
              ? <Tag color="cyan">{val || 'P1'}</Tag>
              : (
                <Select
                  size="small"
                  value={val || 'P1'}
                  style={{ width: 76 }}
                  options={['P0', 'P1', 'P2', 'P3'].map((p) => ({ value: p, label: p }))}
                  onChange={(next) => updateItem(idx, { priority: next })}
                />
              ),
          },
          {
            title: '预期结果 / 说明',
            dataIndex: 'expected_result',
            render: (val: string, row: StructuredDraftItem, idx: number) => rowLocked(row, idx)
              ? <Typography.Text type="secondary">{val || '—'}</Typography.Text>
              : <Input size="small" value={val ?? ''} onChange={(e) => updateItem(idx, { expected_result: e.target.value })} />,
          },
        ]}
      />
    );
  }

  return (
    <Space direction="vertical" className="atp-full-width">
      <Form layout="vertical" size="small">
        <Form.Item label={`${meta.label} 结构化 JSON`}>
          <CodeEditor
            language={meta.codeLanguage ?? 'json'}
            value={JSON.stringify(content, null, 2)}
            height={280}
            readOnly={readOnly}
            onChange={(next) => {
              try {
                onChange?.(JSON.parse(next) as Record<string, unknown>);
              } catch {
                // 等待用户编辑为合法 JSON
              }
            }}
          />
        </Form.Item>
      </Form>
    </Space>
  );
}
