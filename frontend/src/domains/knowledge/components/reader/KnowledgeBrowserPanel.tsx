/**
 * 知识浏览三栏响应式容器（KC02）：
 * - 宽屏（>=1200px / 1440px）：三栏并排，左右侧栏支持一键折叠。
 * - 中屏（~1024px）：左目录 + 中阅读双栏，右溯源栏通过抽屉按需展开。
 * - 窄屏（<992px）：主阅读优先，目录栏与溯源栏均采用抽屉交互，避免挤压与横向溢出。
 */
import {
  InfoCircleOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  UnorderedListOutlined,
} from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Drawer, Grid, Space } from 'antd';
import { useEffect, useState } from 'react';
import {
  knowledgeCenterApi,
  type EvidenceAnchor,
} from '@/domains/knowledge/api/knowledgeCenterApi';
import { KnowledgeCatalogPane } from '@/domains/knowledge/components/reader/KnowledgeCatalogPane';
import {
  KnowledgeReaderPane,
  type ReaderInnerTab,
} from '@/domains/knowledge/components/reader/KnowledgeReaderPane';
import { KnowledgeSourcePane } from '@/domains/knowledge/components/reader/KnowledgeSourcePane';
import { queryKeys } from '@/shared/api/queryKeys';

interface Props {
  projectId: number;
  baseId?: number;
  initialCategory?: string;
  docId?: number;
  version?: number;
  sectionId?: number;
  canEdit: boolean;
  onSelectDocument: (docId?: number, opts?: { version?: number; sectionId?: number }) => void;
  onSelectSection: (sectionId?: number) => void;
  onSelectEvidenceId: (evidenceId?: string) => void;
}

export function KnowledgeBrowserPanel({
  projectId,
  baseId,
  initialCategory,
  docId,
  version,
  sectionId,
  canEdit,
  onSelectDocument,
  onSelectSection,
  onSelectEvidenceId,
}: Props) {
  const screens = Grid.useBreakpoint();
  const isDesktop = Boolean(screens.xl);
  const isMedium = Boolean(screens.lg && !screens.xl);
  const isNarrow = !screens.lg;

  const [leftCollapsed, setLeftCollapsed] = useState(false);
  const [rightCollapsed, setRightCollapsed] = useState(false);
  const [leftDrawerOpen, setLeftDrawerOpen] = useState(false);
  const [rightDrawerOpen, setRightDrawerOpen] = useState(false);
  const [readerTab, setReaderTab] = useState<ReaderInnerTab>('summary');
  const [activeEvidence, setActiveEvidence] = useState<EvidenceAnchor>();
  const [highlightedBlockId, setHighlightedBlockId] = useState<string>();

  useEffect(() => {
    setActiveEvidence(undefined);
    setHighlightedBlockId(undefined);
  }, [docId, sectionId, version]);

  const docDetailQuery = useQuery({
    queryKey: queryKeys.knowledgeCenter.documentDetail(projectId, docId ?? 0, version),
    queryFn: () => knowledgeCenterApi.getDocumentDetail(projectId, docId!, version),
    enabled: Boolean(docId),
  });

  const secDetailQuery = useQuery({
    queryKey: queryKeys.knowledgeCenter.sectionDetail(projectId, docId ?? 0, sectionId ?? 0),
    queryFn: () => knowledgeCenterApi.getSectionDetail(projectId, docId!, sectionId!),
    enabled: Boolean(docId && sectionId),
  });

  const handleSelectEvidence = (ev: EvidenceAnchor) => {
    setActiveEvidence(ev);
    onSelectEvidenceId(ev.evidence_id);
    if (isMedium || isNarrow) {
      setRightDrawerOpen(true);
    } else if (rightCollapsed) {
      setRightCollapsed(false);
    }
  };

  const handleJumpToOriginalBlock = (blockId: string) => {
    setHighlightedBlockId(blockId);
    setReaderTab('original');
    if (isNarrow || isMedium) setRightDrawerOpen(false);
  };

  const handleReturnToSummary = () => {
    setReaderTab('summary');
    setHighlightedBlockId(undefined);
    onSelectEvidenceId(undefined);
  };

  const catalogNode = (
    <KnowledgeCatalogPane
      projectId={projectId}
      baseId={baseId}
      initialCategory={initialCategory}
      selectedDocId={docId}
      selectedVersion={version}
      selectedSectionId={sectionId}
      onSelectDocument={(id) => {
        onSelectDocument(id);
        setReaderTab('summary');
        if (isNarrow) setLeftDrawerOpen(false);
      }}
      onSelectSection={(targetDocId, targetSectionId) => {
        if (targetDocId !== docId) {
          onSelectDocument(targetDocId, { sectionId: targetSectionId });
        } else {
          onSelectSection(targetSectionId);
        }
        setReaderTab('summary');
        if (isNarrow) setLeftDrawerOpen(false);
      }}
    />
  );

  const isHistoricalVersion = Boolean(
    docDetailQuery.data && version !== undefined && version !== docDetailQuery.data.current_version,
  );
  const sourceNode = (
    <KnowledgeSourcePane
      projectId={projectId}
      baseId={baseId}
      documentDetail={docDetailQuery.data}
      sectionDetail={secDetailQuery.data}
      activeEvidence={activeEvidence}
      canEdit={canEdit && !isHistoricalVersion}
      onJumpToOriginalBlock={handleJumpToOriginalBlock}
      onReturnToSummary={handleReturnToSummary}
    />
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <Space wrap style={{ justifyContent: 'space-between', width: '100%' }}>
        <Space size={6}>
          {isNarrow ? (
            <Button size="small" icon={<UnorderedListOutlined />} onClick={() => setLeftDrawerOpen(true)}>
              目录与章节
            </Button>
          ) : (
            <Button
              size="small"
              icon={leftCollapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
              onClick={() => setLeftCollapsed((v) => !v)}
            >
              {leftCollapsed ? '展开目录' : '收起目录'}
            </Button>
          )}
        </Space>
        <Space size={6}>
          {isDesktop ? (
            <Button
              size="small"
              icon={<InfoCircleOutlined />}
              onClick={() => setRightCollapsed((v) => !v)}
            >
              {rightCollapsed ? '展开溯源与操作' : '收起溯源栏'}
            </Button>
          ) : (
            <Button size="small" icon={<InfoCircleOutlined />} onClick={() => setRightDrawerOpen(true)}>
              溯源、审核与交接
            </Button>
          )}
        </Space>
      </Space>

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: isDesktop
            ? `${leftCollapsed ? '0px' : '290px'} minmax(0, 1fr) ${rightCollapsed ? '0px' : '320px'}`
            : isMedium
              ? `${leftCollapsed ? '0px' : '270px'} minmax(0, 1fr)`
              : 'minmax(0, 1fr)',
          gap: 12,
          alignItems: 'start',
          minHeight: 520,
        }}
      >
        {!isNarrow && !leftCollapsed && (
          <div style={{ minWidth: 0, maxHeight: '72vh', overflowY: 'auto' }}>{catalogNode}</div>
        )}

        <div
          style={{
            minWidth: 0,
            padding: 12,
            borderRadius: 'var(--atp-radius-md)',
            border: '1px solid var(--atp-border)',
            background: 'var(--atp-surface)',
          }}
        >
          <KnowledgeReaderPane
            projectId={projectId}
            documentDetail={docDetailQuery.data}
            viewingVersion={version}
            sectionDetail={secDetailQuery.data}
            loading={Boolean(docId && docDetailQuery.isPending)}
            activeTab={readerTab}
            onTabChange={setReaderTab}
            highlightedBlockId={highlightedBlockId}
            onClearSection={() => onSelectSection(undefined)}
            onSelectEvidence={handleSelectEvidence}
            onReturnToSummary={handleReturnToSummary}
          />
        </div>

        {isDesktop && !rightCollapsed && (
          <div style={{ minWidth: 0, maxHeight: '72vh', overflowY: 'auto' }}>{sourceNode}</div>
        )}
      </div>

      <Drawer
        title="知识目录与章节树"
        placement="left"
        width={320}
        open={leftDrawerOpen}
        onClose={() => setLeftDrawerOpen(false)}
      >
        {catalogNode}
      </Drawer>

      <Drawer
        title="来源溯源、审核与 SuperAgent 交接"
        placement="right"
        width={360}
        open={rightDrawerOpen}
        onClose={() => setRightDrawerOpen(false)}
      >
        {sourceNode}
      </Drawer>
    </div>
  );
}
