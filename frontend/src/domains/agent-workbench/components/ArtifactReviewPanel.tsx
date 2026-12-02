/**
 * 结构化产物审核、乐观锁草稿编辑、Reviewer 审查报告与幂等入库面板：
 * - 复用 ArtifactRenderer 与 ArtifactDiff；
 * - 保存时严格校验 expected_version，409 冲突提供清晰提示与刷新合并；
 * - 支持退回返修、局部采纳 AI 建议、回滚与勾选子集幂等入库。
 */
import { CheckCircleOutlined, ReloadOutlined, RollbackOutlined, SaveOutlined } from '@ant-design/icons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Card, Checkbox, Input, Select, Space, Tag, Typography } from 'antd';
import axios from 'axios';
import { useEffect, useMemo, useRef, useState } from 'react';
import { superagentApi, type CommittedRecordRef, type SuperAgentArtifact } from '../api/superagentApi';
import { ArtifactDiffSection } from './ArtifactDiffSection';
import { ArtifactReportAndCommits, extractSelectableItems } from './ArtifactReportAndCommits';
import { getErrorMessage } from '@/shared/api/httpClient';
import { ArtifactRenderer, getArtifactMeta } from '@/shared/artifacts/ArtifactRegistry';
import { committedItemIds } from '@/shared/artifacts/DomainDraftEditors';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';

interface ArtifactReviewPanelProps {
  projectId: number;
  artifacts: SuperAgentArtifact[];
  selectedArtifactId?: number | null;
  onSelectArtifact?: (id: number) => void;
  onArtifactChanged?: () => void;
}

export function ArtifactReviewPanel({
  projectId, artifacts, selectedArtifactId, onSelectArtifact, onArtifactChanged,
}: ArtifactReviewPanelProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [internalId, setInternalId] = useState<number>();
  const activeId = selectedArtifactId ?? internalId ?? artifacts[0]?.id;

  const [draftContent, setDraftContent] = useState<Record<string, unknown>>({});
  const [dirty, setDirty] = useState(false);
  const [changeNote, setChangeNote] = useState('');
  const [selectedItemIds, setSelectedItemIds] = useState<string[]>([]);
  const lastArtifactId = useRef<number | null>(null);
  const [conflictNotice, setConflictNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [reworkOpen, setReworkOpen] = useState(false);
  const [reworkFeedback, setReworkFeedback] = useState('');
  const [latestCommitted, setLatestCommitted] = useState<CommittedRecordRef[]>([]);

  const detailQuery = useQuery({
    queryKey: ['superagent', projectId, 'artifact-detail', activeId],
    queryFn: () => superagentApi.getArtifact(projectId, activeId!),
    enabled: Boolean(activeId),
  });

  const detail = detailQuery.data;
  const selectableItems = useMemo(() => extractSelectableItems(draftContent), [draftContent]);

  useEffect(() => {
    if (!detail) return;
    setDraftContent(detail.current_content ?? {});
    setDirty(false);
    setConflictNotice('');
    setLatestCommitted([]);
    const ids = extractSelectableItems(detail.current_content ?? {}).map((x) => x.id);
    const sameArtifact = lastArtifactId.current === detail.artifact.id;
    lastArtifactId.current = detail.artifact.id;
    setSelectedItemIds((previous) => sameArtifact
      ? previous.filter((id) => ids.includes(id))
      : detail.artifact.artifact_type === 'script' ? ids.slice(0, 1) : ids);
  }, [detail]);

  if (artifacts.length === 0) {
    return <EmptyState description="当前任务尚未产出结构化草稿产物，Worker 完成后会自动在此出现。" />;
  }

  const refreshArtifact = async () => {
    await queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'artifact-detail', activeId] });
    onArtifactChanged?.();
  };

  async function handleSaveEdit() {
    if (!detail) return;
    setBusy(true);
    setConflictNotice('');
    try {
      await superagentApi.saveArtifactEdit(projectId, detail.artifact.id, {
        expected_version: detail.artifact.version,
        content_json: draftContent,
        change_note: changeNote.trim() || '人工编辑草稿',
      });
      setChangeNote('');
      setDirty(false);
      message.success('草稿已按乐观锁安全保存并生成新修订');
      await refreshArtifact();
    } catch (cause) {
      if (axios.isAxiosError(cause) && cause.response?.status === 409) {
        setConflictNotice(getErrorMessage(cause, '检测到产物版本冲突（409），请先加载最新版本对比合并。'));
      } else {
        message.error(getErrorMessage(cause));
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleCommit() {
    if (!detail) return;
    if (dirty) {
      message.warning('请先保存当前草稿编辑，再执行审核入库');
      return;
    }
    setBusy(true);
    try {
      const res = await superagentApi.commitArtifact(projectId, detail.artifact.id, {
        approved_revision: detail.artifact.current_revision,
        selected_item_ids: selectableItems.length > 0 ? selectedItemIds : undefined,
      });
      setLatestCommitted(res.committed);
      message.success(`审核入库完成：共入库 ${res.committed.length} 项（跳过未选 ${res.skipped_unselected} 项）`);
      await refreshArtifact();
    } catch (cause) {
      message.error(getErrorMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  async function handleRework() {
    if (!detail || !reworkFeedback.trim()) return;
    setBusy(true);
    try {
      await superagentApi.reworkArtifact(projectId, detail.artifact.id, reworkFeedback.trim());
      setReworkFeedback('');
      setReworkOpen(false);
      message.success('已退回返修并记录评审反馈');
      await refreshArtifact();
    } catch (cause) {
      message.error(getErrorMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  if (detailQuery.isPending) return <LoadingState tip="正在加载产物修订详情…" />;
  if (detailQuery.isError || !detail) return <ErrorState error={detailQuery.error} onRetry={detailQuery.refetch} />;

  const art = detail.artifact;
  const meta = getArtifactMeta(art.artifact_type);

  return (
    <Space direction="vertical" size={12} className="atp-full-width">
      <div className="atp-toolbar" style={{ marginBottom: 0 }}>
        <Space wrap size={8}>
          <Select
            size="small" style={{ width: 240 }} value={activeId}
            onChange={(id) => { setInternalId(id); onSelectArtifact?.(id); }}
            options={artifacts.map((a) => ({ value: a.id, label: `#${a.id} ${a.title} (r${a.current_revision})` }))}
          />
          <Tag color="blue">{meta.label}</Tag>
          <StatusTag value={art.status} />
          <StatusTag value={art.review_status} />
          <Tag>r{art.current_revision} · 乐观锁 v{art.version}</Tag>
        </Space>
        <Button size="small" icon={<ReloadOutlined />} onClick={() => void refreshArtifact()}>刷新</Button>
      </div>

      {conflictNotice ? (
        <Alert
          type="error" showIcon message="保存冲突（HTTP 409）" description={conflictNotice}
          action={<Button size="small" type="primary" onClick={() => void refreshArtifact()}>加载最新版本并合并</Button>}
        />
      ) : null}

      <ArtifactReportAndCommits
        artifact={art} latestCommitted={latestCommitted} reworkOpen={reworkOpen}
        reworkFeedback={reworkFeedback} busy={busy} onChangeFeedback={setReworkFeedback}
        onCloseRework={() => setReworkOpen(false)} onConfirmRework={() => void handleRework()}
      />

      <Card
        size="small" title={`草稿编辑器（${art.title}）`}
        extra={(
          <Space wrap size={6}>
            <Input size="small" placeholder="变更备注" style={{ width: 130 }} value={changeNote} onChange={(e) => setChangeNote(e.target.value)} />
            <Button size="small" icon={<SaveOutlined />} loading={busy} disabled={!dirty} onClick={() => void handleSaveEdit()}>保存草稿</Button>
            <Button size="small" icon={<RollbackOutlined />} disabled={busy} onClick={() => setReworkOpen(true)}>退回返修</Button>
            <Button
              size="small" type="primary" icon={<CheckCircleOutlined />} loading={busy}
              disabled={selectableItems.length > 0 && selectedItemIds.length === 0}
              onClick={() => void handleCommit()}
            >
              审核入库{selectableItems.length > 0 ? ` (${selectedItemIds.length}/${selectableItems.length})` : ''}
            </Button>
          </Space>
        )}
      >
        <Space direction="vertical" size={10} className="atp-full-width">
          {selectableItems.length > 0 && (meta.editorMode !== 'structured_list' || !Array.isArray(draftContent.items)) ? (
            <Space wrap size={8}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>勾选入库子集：</Typography.Text>
              {selectableItems.map((it) => (
                <Checkbox
                  key={it.id} checked={selectedItemIds.includes(it.id)}
                  onChange={(e) => setSelectedItemIds((prev) => (
                    e.target.checked ? Array.from(new Set([...prev, it.id])) : prev.filter((x) => x !== it.id)
                  ))}
                >
                  {it.label}
                </Checkbox>
              ))}
            </Space>
          ) : null}
          <ArtifactRenderer
            artifactType={art.artifact_type} content={draftContent}
            lockedItemIds={committedItemIds(art.committed_refs_json)}
            selectedItemIds={selectedItemIds} onSelectItemIds={setSelectedItemIds}
            onChange={(next) => { setDraftContent(next); setDirty(true); }}
          />
        </Space>
      </Card>

      <ArtifactDiffSection
        projectId={projectId} artifact={art} revisions={detail.revisions}
        suggestions={detail.suggestions} onMutated={refreshArtifact}
      />
    </Space>
  );
}
