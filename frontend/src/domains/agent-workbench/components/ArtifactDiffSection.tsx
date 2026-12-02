/**
 * 产物版本历史、独立 AI 建议修订、Diff 对比、局部选择性采纳与一键回滚面板。
 */
import { CheckOutlined, CloseOutlined, DiffOutlined, RollbackOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Alert, App, Button, Card, Popconfirm, Select, Space, Table, Tag, Typography } from 'antd';
import { useEffect, useState } from 'react';
import {
  superagentApi,
  type ArtifactItemDiff,
  type ArtifactRevision,
  type SuperAgentArtifact,
} from '../api/superagentApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { ArtifactDiff } from '@/shared/artifacts/ArtifactDiff';
import { formatDateTime } from '@/shared/lib/formatters';

interface ArtifactDiffSectionProps {
  projectId: number;
  artifact: SuperAgentArtifact;
  revisions: ArtifactRevision[];
  suggestions: ArtifactRevision[];
  onMutated: () => Promise<void>;
}

export function ArtifactDiffSection({
  projectId, artifact, revisions, suggestions, onMutated,
}: ArtifactDiffSectionProps) {
  const { message } = App.useApp();
  const [fromRev, setFromRev] = useState<number>(artifact.current_revision);
  const [toRev, setToRev] = useState<number>(suggestions[0]?.revision_no ?? artifact.current_revision);
  const [fieldDecisions, setFieldDecisions] = useState<Record<string, 'accepted' | 'rejected'>>({});
  const [itemDecisions, setItemDecisions] = useState<Record<string, 'accepted' | 'rejected'>>({});
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const compare = suggestions[0]?.revision_no
      ?? revisions.find((r) => r.revision_no !== artifact.current_revision)?.revision_no
      ?? artifact.current_revision;
    setFromRev(artifact.current_revision);
    setToRev(compare);
    setFieldDecisions({});
    setItemDecisions({});
  }, [artifact.id, artifact.current_revision, revisions, suggestions]);

  const diffQuery = useQuery({
    queryKey: ['superagent', projectId, 'artifact-diff', artifact.id, fromRev, toRev],
    queryFn: () => superagentApi.diffArtifact(projectId, artifact.id, fromRev, toRev),
    enabled: Boolean(fromRev && toRev && fromRev !== toRev),
  });

  const fromRevObj = revisions.find((r) => r.revision_no === fromRev);
  const toRevObj = revisions.find((r) => r.revision_no === toRev);
  const acceptedFields = Object.entries(fieldDecisions).filter(([, v]) => v === 'accepted').map(([k]) => k);
  const acceptedItems = Object.entries(itemDecisions).filter(([, v]) => v === 'accepted').map(([k]) => k);
  const rejectedItems = Object.entries(itemDecisions).filter(([, v]) => v === 'rejected').map(([k]) => k);
  const hasDecisions = acceptedFields.length > 0 || acceptedItems.length > 0 || rejectedItems.length > 0;
  const revOptions = revisions.map((r) => ({
    value: r.revision_no,
    label: `r${r.revision_no}${r.is_suggestion ? ' [AI建议]' : ''}`,
  }));

  async function handleSelectiveApply() {
    setBusy(true);
    try {
      await superagentApi.selectiveApplyArtifact(projectId, artifact.id, {
        source_revision: toRev,
        expected_version: artifact.version,
        accepted_item_ids: acceptedItems.length ? acceptedItems : undefined,
        rejected_item_ids: rejectedItems.length ? rejectedItems : undefined,
        accepted_fields: acceptedFields.length ? acceptedFields : undefined,
      });
      message.success(`已局部采纳 r${toRev} 的所选变更`);
      await onMutated();
    } catch (cause) {
      message.error(getErrorMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  async function handleRollback(revNo: number) {
    setBusy(true);
    try {
      await superagentApi.rollbackArtifact(projectId, artifact.id, revNo, artifact.version);
      message.success(`已回滚至 r${revNo} 并生成新修订`);
      await onMutated();
    } catch (cause) {
      message.error(getErrorMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Space direction="vertical" size={12} className="atp-full-width">
      {suggestions.length > 0 ? (
        <Alert
          type="info" showIcon
          message={`收到 ${suggestions.length} 条 AI 独立修订建议（未覆盖人工草稿，可先对比再局部采纳）`}
          description={(
            <Space wrap size={6} style={{ marginTop: 4 }}>
              {suggestions.map((s) => (
                <Button
                  key={s.id} size="small" icon={<DiffOutlined />}
                  onClick={() => { setFromRev(artifact.current_revision); setToRev(s.revision_no); setFieldDecisions({}); setItemDecisions({}); }}
                >
                  对比 r{artifact.current_revision} → 建议 r{s.revision_no} ({s.author_label})
                </Button>
              ))}
            </Space>
          )}
        />
      ) : null}

      <Card
        size="small" title="版本对比与选择性采纳"
        extra={(
          <Space wrap size={6}>
            <Select size="small" style={{ width: 118 }} value={fromRev} options={revOptions}
              onChange={(v) => { setFromRev(v); setFieldDecisions({}); setItemDecisions({}); }} />
            <span>→</span>
            <Select size="small" style={{ width: 118 }} value={toRev} options={revOptions}
              onChange={(v) => { setToRev(v); setFieldDecisions({}); setItemDecisions({}); }} />
            <Button size="small" type="primary" loading={busy} disabled={fromRev === toRev || !hasDecisions}
              onClick={() => void handleSelectiveApply()}>
              应用所选变更
            </Button>
          </Space>
        )}
      >
        {fromRev === toRev ? (
          <Typography.Text type="secondary">请选择两个不同修订版本进行对比（或点击上方 AI 建议按钮）。</Typography.Text>
        ) : (
          <Space direction="vertical" size={10} className="atp-full-width">
            {diffQuery.data ? (
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                变更字段 {diffQuery.data.changed_field_count} 项 · 变更条目 {diffQuery.data.item_diffs.length} 项
              </Typography.Text>
            ) : null}
            <ArtifactDiff
              artifactType={artifact.artifact_type}
              beforeContent={fromRevObj?.content_json ?? {}}
              afterContent={toRevObj?.content_json ?? {}}
              fromRevision={fromRev}
              toRevision={toRev}
              decisions={fieldDecisions}
              onDecide={(key, decision) => setFieldDecisions((prev) => ({ ...prev, [key]: decision }))}
            />
            {(diffQuery.data?.item_diffs.length ?? 0) > 0 ? (
              <Table<ArtifactItemDiff>
                size="small" rowKey="item_id" pagination={false} dataSource={diffQuery.data?.item_diffs ?? []}
                columns={[
                  { title: '条目 ID', dataIndex: 'item_id', width: 96, render: (v: string) => <Tag>{v}</Tag> },
                  { title: '动作', dataIndex: 'action', width: 82, render: (v: string) => <Tag color={v === 'added' ? 'green' : v === 'removed' ? 'red' : 'blue'}>{v}</Tag> },
                  { title: '变更摘要', key: 'summary', render: (_: unknown, row) => `${String(row.new?.title ?? row.old?.title ?? row.item_id)}${row.changed_fields?.length ? `（${row.changed_fields.join(', ')}）` : ''}` },
                  {
                    title: '局部采纳', key: 'decision', width: 146,
                    render: (_: unknown, row) => {
                      const cur = itemDecisions[row.item_id];
                      return (
                        <Space size={4}>
                          <Button size="small" type={cur === 'accepted' ? 'primary' : 'default'} icon={<CheckOutlined />}
                            onClick={() => setItemDecisions((p) => ({ ...p, [row.item_id]: 'accepted' }))}>采纳</Button>
                          <Button size="small" danger={cur === 'rejected'} icon={<CloseOutlined />}
                            onClick={() => setItemDecisions((p) => ({ ...p, [row.item_id]: 'rejected' }))}>拒绝</Button>
                        </Space>
                      );
                    },
                  },
                ]}
              />
            ) : null}
          </Space>
        )}
      </Card>

      <Card size="small" title={`修订历史与一键回滚 (${revisions.length})`}>
        <Table<ArtifactRevision>
          size="small" rowKey="id" pagination={false} dataSource={revisions}
          columns={[
            {
              title: '修订', dataIndex: 'revision_no', width: 112,
              render: (v: number, row) => <Space size={4}><Tag color={v === artifact.current_revision ? 'cyan' : 'default'}>r{v}</Tag>{row.is_suggestion ? <Tag color="purple">AI建议</Tag> : null}</Space>,
            },
            { title: '作者', key: 'author', width: 132, render: (_: unknown, r) => r.author_label || r.author_type },
            { title: '说明', key: 'note', ellipsis: true, render: (_: unknown, r) => String(r.diff_summary_json?.note ?? r.diff_summary_json?.summary ?? '—') },
            { title: '时间', dataIndex: 'created_at', width: 148, render: (v: string) => formatDateTime(v) },
            {
              title: '操作', key: 'ops', width: 88,
              render: (_: unknown, row) => (
                <Popconfirm title={`确认回滚草稿至 r${row.revision_no}？将生成新修订保留历史。`} onConfirm={() => void handleRollback(row.revision_no)}>
                  <Button size="small" icon={<RollbackOutlined />} disabled={busy || row.revision_no === artifact.current_revision}>回滚</Button>
                </Popconfirm>
              ),
            },
          ]}
        />
      </Card>
    </Space>
  );
}
