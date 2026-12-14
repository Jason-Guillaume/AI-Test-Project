/**
 * 知识浏览左侧目录栏（KC02）：
 * 分页文档目录、多维筛选（关键词/分类/来源格式/解析态/摘要态）、懒加载章节树与键盘导航。
 */
import { CaretDownOutlined, CaretRightOutlined, SearchOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Input, Pagination, Select, Space, Tag, Typography } from 'antd';
import { type KeyboardEvent, useEffect, useState } from 'react';
import { knowledgeCenterApi, type CatalogDocumentItemOut } from '@/domains/knowledge/api/knowledgeCenterApi';
import {
  CATEGORY_LABELS,
  PIPELINE_STATUS_META,
  SUMMARY_STATUS_META,
} from '@/domains/knowledge/components/knowledgeLabels';
import { CatalogSectionList } from '@/domains/knowledge/components/reader/CatalogSectionList';
import { queryKeys } from '@/shared/api/queryKeys';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';

interface Props {
  projectId: number;
  baseId?: number;
  initialCategory?: string;
  selectedDocId?: number;
  selectedVersion?: number;
  selectedSectionId?: number;
  onSelectDocument: (docId: number) => void;
  onSelectSection: (docId: number, sectionId: number) => void;
}

const SOURCE_OPTIONS = [
  { value: 'markdown', label: 'Markdown' },
  { value: 'pdf', label: 'PDF' },
  { value: 'docx', label: 'Word' },
  { value: 'txt', label: '纯文本' },
  { value: 'openapi', label: 'OpenAPI' },
];

const PARSE_OPTIONS = [
  { value: 'parsed', label: '解析完成' },
  { value: 'pending', label: '待解析' },
  { value: 'failed', label: '解析失败' },
];

export function KnowledgeCatalogPane({
  projectId, baseId, initialCategory, selectedDocId, selectedVersion,
  selectedSectionId, onSelectDocument, onSelectSection,
}: Props) {
  const [keyword, setKeyword] = useState('');
  const [category, setCategory] = useState<string | undefined>(initialCategory);
  const [sourceType, setSourceType] = useState<string | undefined>();
  const [parseStatus, setParseStatus] = useState<string | undefined>();
  const [summaryStatus, setSummaryStatus] = useState<string | undefined>();
  const [page, setPage] = useState(1);
  const [expandedDocs, setExpandedDocs] = useState<Record<number, boolean>>({});

  useEffect(() => { setCategory(initialCategory); setPage(1); }, [initialCategory]);
  useEffect(() => {
    if (selectedDocId) setExpandedDocs((prev) => ({ ...prev, [selectedDocId]: true }));
  }, [selectedDocId]);

  const queryParams = {
    knowledge_base_id: baseId, q: keyword.trim() || undefined,
    category, source_type: sourceType, parse_status: parseStatus,
    summary_status: summaryStatus, page, page_size: 20,
  };

  const catalogQuery = useQuery({
    queryKey: queryKeys.knowledgeCenter.catalog(projectId, queryParams),
    queryFn: () => knowledgeCenterApi.listCatalog(projectId, queryParams),
  });

  const items: CatalogDocumentItemOut[] = catalogQuery.data?.items ?? [];

  const handleKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (items.length === 0 || (e.key !== 'ArrowDown' && e.key !== 'ArrowUp')) return;
    e.preventDefault();
    const idx = items.findIndex((item) => item.id === selectedDocId);
    const nextIdx = e.key === 'ArrowDown'
      ? Math.min(idx + 1, items.length - 1)
      : Math.max(idx <= 0 ? 0 : idx - 1, 0);
    onSelectDocument(items[nextIdx].id);
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8, height: '100%', minHeight: 0 }}>
      <Input
        allowClear size="small"
        prefix={<SearchOutlined style={{ color: 'var(--atp-muted)' }} />}
        placeholder="搜索文档标题或关键字..."
        value={keyword}
        onChange={(e) => { setKeyword(e.target.value); setPage(1); }}
      />

      <Space wrap size={6} style={{ width: '100%' }}>
        <Select
          allowClear size="small" placeholder="分类" value={category} style={{ width: 108 }}
          onChange={(v) => { setCategory(v); setPage(1); }}
          options={Object.entries(CATEGORY_LABELS).map(([value, label]) => ({ value, label }))}
        />
        <Select
          allowClear size="small" placeholder="格式" value={sourceType} style={{ width: 92 }}
          onChange={(v) => { setSourceType(v); setPage(1); }}
          options={SOURCE_OPTIONS}
        />
        <Select
          allowClear size="small" placeholder="解析态" value={parseStatus} style={{ width: 94 }}
          onChange={(v) => { setParseStatus(v); setPage(1); }}
          options={PARSE_OPTIONS}
        />
        <Select
          allowClear size="small" placeholder="摘要态" value={summaryStatus} style={{ width: 102 }}
          onChange={(v) => { setSummaryStatus(v); setPage(1); }}
          options={Object.entries(SUMMARY_STATUS_META).map(([value, meta]) => ({ value, label: meta.label }))}
        />
      </Space>

      <div
        role="listbox" aria-label="知识文档目录" tabIndex={0} onKeyDown={handleKeyDown}
        style={{
          flex: 1, minHeight: 240, overflowY: 'auto', padding: 6,
          border: '1px solid var(--atp-border)', borderRadius: 'var(--atp-radius-md)',
          background: 'var(--atp-surface)', display: 'flex', flexDirection: 'column', gap: 4,
        }}
      >
        {catalogQuery.isPending ? (
          <LoadingState tip="加载目录..." />
        ) : catalogQuery.isError ? (
          <ErrorState error={catalogQuery.error} onRetry={catalogQuery.refetch} />
        ) : items.length === 0 ? (
          <EmptyState description="当前筛选条件下暂无匹配文档" />
        ) : (
          items.map((doc) => {
            const isSelected = doc.id === selectedDocId;
            const isExpanded = Boolean(expandedDocs[doc.id]);
            const sumMeta = SUMMARY_STATUS_META[doc.summary_status as keyof typeof SUMMARY_STATUS_META] ?? { label: doc.summary_status, color: 'default' };
            const parseMeta = PIPELINE_STATUS_META[doc.parse_status] ?? { label: doc.parse_status, color: 'default' };
            return (
              <div
                key={doc.id} role="option" aria-selected={isSelected}
                style={{
                  borderRadius: 'var(--atp-radius-sm)', padding: 6,
                  border: `1px solid ${isSelected ? 'var(--atp-brand)' : 'transparent'}`,
                  background: isSelected && !selectedSectionId ? 'var(--atp-brandSoft)' : 'transparent',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'flex-start', gap: 4 }}>
                  <button
                    type="button" aria-label={isExpanded ? '收起章节' : '展开章节'}
                    onClick={() => setExpandedDocs((prev) => ({ ...prev, [doc.id]: !prev[doc.id] }))}
                    style={{ border: 'none', background: 'transparent', cursor: 'pointer', padding: '2px 4px', color: 'var(--atp-muted)' }}
                  >
                    {isExpanded ? <CaretDownOutlined /> : <CaretRightOutlined />}
                  </button>
                  <button
                    type="button" onClick={() => onSelectDocument(doc.id)}
                    style={{ flex: 1, minWidth: 0, border: 'none', background: 'transparent', textAlign: 'left', cursor: 'pointer', padding: 0 }}
                  >
                    <Typography.Text
                      strong={isSelected} ellipsis={{ tooltip: doc.title }}
                      style={{ display: 'block', color: isSelected ? 'var(--atp-brand)' : 'var(--atp-text)' }}
                    >
                      {doc.title}
                    </Typography.Text>
                    <Space size={4} wrap style={{ marginTop: 2 }}>
                      <Tag style={{ marginInlineEnd: 0, fontSize: 11 }}>v{doc.current_version}</Tag>
                      <Tag color={parseMeta.color} style={{ marginInlineEnd: 0, fontSize: 11 }}>{parseMeta.label}</Tag>
                      <Tag color={sumMeta.color} style={{ marginInlineEnd: 0, fontSize: 11 }}>{sumMeta.label}</Tag>
                    </Space>
                  </button>
                </div>
                {isExpanded && (
                  <div style={{ marginTop: 4 }}>
                    <CatalogSectionList
                      projectId={projectId} documentId={doc.id}
                      version={isSelected ? selectedVersion : undefined}
                      selectedSectionId={isSelected ? selectedSectionId : undefined}
                      onSelectSection={(secId) => onSelectSection(doc.id, secId)}
                    />
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>

      {(catalogQuery.data?.total ?? 0) > 20 && (
        <Pagination size="small" simple current={page} pageSize={20} total={catalogQuery.data?.total ?? 0} onChange={setPage} />
      )}
    </div>
  );
}
