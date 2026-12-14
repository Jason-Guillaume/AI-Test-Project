/**
 * 文档章节懒加载树节点列表：按稳定 section_id 渲染章节，支持长同级列表“加载更多”。
 */
import { FileTextOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Spin, Tag, Typography } from 'antd';
import { useState } from 'react';
import {
  knowledgeCenterApi,
  type SectionNodeOut,
} from '@/domains/knowledge/api/knowledgeCenterApi';
import { formatPageRange, SUMMARY_STATUS_META } from '@/domains/knowledge/components/knowledgeLabels';
import { queryKeys } from '@/shared/api/queryKeys';

interface Props {
  projectId: number;
  documentId: number;
  version?: number;
  selectedSectionId?: number;
  onSelectSection: (sectionId: number) => void;
}

const PAGE_SIZE = 30;

export function CatalogSectionList({
  projectId,
  documentId,
  version,
  selectedSectionId,
  onSelectSection,
}: Props) {
  const [limit, setLimit] = useState(PAGE_SIZE);

  const sectionsQuery = useQuery({
    queryKey: queryKeys.knowledgeCenter.sections(projectId, documentId, { version, page: 1, page_size: limit }),
    queryFn: () =>
      knowledgeCenterApi.listSections(projectId, documentId, {
        version,
        page: 1,
        page_size: limit,
      }),
  });

  if (sectionsQuery.isPending) {
    return (
      <div style={{ padding: '6px 12px' }}>
        <Spin size="small" /> <Typography.Text type="secondary">加载章节目录...</Typography.Text>
      </div>
    );
  }

  if (sectionsQuery.isError) {
    return (
      <Typography.Text type="danger" style={{ fontSize: 12, paddingLeft: 16 }}>
        章节目录加载失败
      </Typography.Text>
    );
  }

  const items: SectionNodeOut[] = sectionsQuery.data?.items ?? [];
  const total = sectionsQuery.data?.total ?? 0;

  if (items.length === 0) {
    return (
      <Typography.Text type="secondary" style={{ fontSize: 12, paddingLeft: 20, display: 'block' }}>
        暂无结构化章节
      </Typography.Text>
    );
  }

  return (
    <div style={{ paddingLeft: 14, display: 'flex', flexDirection: 'column', gap: 2 }}>
      {items.map((sec) => {
        const active = sec.id === selectedSectionId;
        const sumMeta = sec.summary_status
          ? SUMMARY_STATUS_META[sec.summary_status as keyof typeof SUMMARY_STATUS_META]
          : undefined;
        return (
          <button
            key={sec.id}
            type="button"
            onClick={() => onSelectSection(sec.id)}
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 6,
              width: '100%',
              textAlign: 'left',
              padding: `4px 8px 4px ${Math.min(sec.depth, 4) * 10 + 8}px`,
              border: 'none',
              borderRadius: 'var(--atp-radius-sm)',
              background: active ? 'var(--atp-brandSoft)' : 'transparent',
              color: active ? 'var(--atp-brand)' : 'var(--atp-text)',
              cursor: 'pointer',
              fontSize: 12.5,
            }}
          >
            <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: 1 }}>
              <FileTextOutlined style={{ marginRight: 6, color: 'var(--atp-muted)' }} />
              {sec.title}
            </span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, flexShrink: 0 }}>
              <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                {formatPageRange(sec.page_start, sec.page_end)}
              </Typography.Text>
              {sumMeta && sec.summary_status !== 'not_generated' && (
                <Tag color={sumMeta.color} style={{ marginInlineEnd: 0, fontSize: 11 }}>
                  {sumMeta.label}
                </Tag>
              )}
            </span>
          </button>
        );
      })}
      {items.length < total && (
        <Button
          type="link"
          size="small"
          onClick={() => setLimit((prev) => prev + PAGE_SIZE)}
          style={{ alignSelf: 'flex-start', paddingLeft: 8 }}
        >
          加载更多章节（已显示 {items.length}/{total}）
        </Button>
      )}
    </div>
  );
}
