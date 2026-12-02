/**
 * 产物 Reviewer 审查报告摘要、已入库真实业务记录链接区与退回返修弹窗。
 */
import { Alert, Card, Input, Modal, Space, Tag, Typography } from 'antd';
import { Link } from 'react-router-dom';
import type { CommittedRecordRef, SuperAgentArtifact } from '../api/superagentApi';
import { getArtifactMeta } from '@/shared/artifacts/ArtifactRegistry';
import { StatusTag } from '@/shared/components/StatusTag';

interface ArtifactReportAndCommitsProps {
  artifact: SuperAgentArtifact;
  latestCommitted: CommittedRecordRef[];
  reworkOpen: boolean;
  reworkFeedback: string;
  busy: boolean;
  onChangeFeedback: (val: string) => void;
  onCloseRework: () => void;
  onConfirmRework: () => void;
}

const LIST_KEYS = ['items', 'cases', 'test_points', 'rules', 'requirements'] as const;

export function extractSelectableItems(content: Record<string, unknown>): Array<{ id: string; label: string }> {
  for (const key of LIST_KEYS) {
    const arr = content[key];
    if (Array.isArray(arr)) {
      return arr
        .filter((it): it is Record<string, unknown> => Boolean(it && typeof it === 'object'))
        .map((it, idx) => {
          const id = String(it.item_id ?? it.id ?? it.key ?? it.code ?? `idx_${idx}`);
          const label = String(it.title ?? it.name ?? it.path ?? it.rel_path ?? id);
          return { id, label };
        });
    }
  }
  return [];
}

function buildRecordLabel(ref: CommittedRecordRef): string {
  const idPart = ref.defect_key
    ?? ref.code
    ?? ref.rel_path
    ?? (ref.id ? `#${ref.id}` : ref.artifact_id ? `产物#${ref.artifact_id}` : '');
  return `${ref.resource_type ?? '记录'} ${idPart}${ref.title ? ` · ${ref.title}` : ''}`.trim();
}

export function ArtifactReportAndCommits({
  artifact,
  latestCommitted,
  reworkOpen,
  reworkFeedback,
  busy,
  onChangeFeedback,
  onCloseRework,
  onConfirmRework,
}: ArtifactReportAndCommitsProps) {
  const report = artifact.review_report_json ?? {};
  const det = (report.deterministic ?? {}) as Record<string, unknown>;
  const duplicates = Array.isArray(det.duplicates) ? det.duplicates : [];
  const schemaErrors = Array.isArray(det.schema_errors) ? (det.schema_errors as string[]) : [];
  const humanFeedback = Array.isArray(report.human_feedback)
    ? (report.human_feedback as Array<{ user?: string; feedback?: string }>)
    : [];
  const persistedRefs = Object.values(artifact.committed_refs_json ?? {});
  const displayRefs = latestCommitted.length > 0 ? latestCommitted : persistedRefs;

  return (
    <>
      <Card size="small" title="独立 Reviewer 审查报告">
        <Space direction="vertical" size={6} className="atp-full-width">
          <Space wrap size={8}>
            <StatusTag value={String(report.decision ?? artifact.review_status)} />
            {typeof report.score === 'number' ? <Tag color="cyan">质量分：{report.score}</Tag> : null}
            {report.reviewer_model ? (
              <Tag>复审模型：{String(report.reviewer_model)} ({String(report.reviewer_provider ?? '')})</Tag>
            ) : null}
            {duplicates.length > 0 ? <Tag color="warning">高相似重复项 {duplicates.length} 条</Tag> : null}
          </Space>
          <Typography.Text style={{ fontSize: 12.5 }}>
            {String(report.summary ?? '等待 Reviewer 完成复审或可由人工直接审校。')}
          </Typography.Text>
          {schemaErrors.length > 0 ? (
            <Alert type="warning" showIcon message={`规则门禁问题：${schemaErrors.join('；')}`} />
          ) : null}
          {humanFeedback.length > 0 ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              最新人工返修意见：{humanFeedback[humanFeedback.length - 1]?.feedback}
            </Typography.Text>
          ) : null}
        </Space>
      </Card>

      {displayRefs.length > 0 ? (
        <Alert
          type="success"
          showIcon
          message={`已正式入库业务记录（${displayRefs.length} 项）`}
          description={(
            <Space wrap size={8} style={{ marginTop: 4 }}>
              {displayRefs.map((ref, idx) => {
                const targetMeta = getArtifactMeta(ref.resource_type ?? artifact.artifact_type);
                return (
                  <Tag key={`${ref.item_id ?? idx}-${ref.id ?? idx}`} color="green">
                    <Link to={targetMeta.businessRoute}>
                      {buildRecordLabel(ref)} {ref.idempotent_reused ? '(幂等复用)' : `(${ref.action ?? '已写入'})`}
                    </Link>
                  </Tag>
                );
              })}
            </Space>
          )}
        />
      ) : null}

      <Modal
        title="退回产物返修"
        open={reworkOpen}
        confirmLoading={busy}
        onCancel={onCloseRework}
        onOk={onConfirmRework}
      >
        <Input.TextArea
          rows={4}
          placeholder="请输入具体的返修要求（如补充幂等/越权边界用例、修正断言字段等）"
          value={reworkFeedback}
          onChange={(e) => onChangeFeedback(e.target.value)}
        />
      </Modal>
    </>
  );
}
