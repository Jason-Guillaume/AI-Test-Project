/**
 * 统一产物差异对比组件（ArtifactDiff）：
 * - 对脚本/代码/Markdown/JSON 使用 Monaco CodeDiffEditor；
 * - 对结构化业务条目（用例、测试点、接口、规则等）展示字段级增删改与选择性采纳。
 */
import { CheckOutlined, CloseOutlined } from '@ant-design/icons';
import { Button, Space, Table, Tag, Typography } from 'antd';
import { CodeDiffEditor } from '@/shared/components/CodeDiffEditor';

export interface FieldDiffEntry {
  key: string;
  field: string;
  before: string;
  after: string;
  decision?: 'accepted' | 'rejected' | 'pending';
}

export interface ArtifactDiffProps {
  artifactType: string;
  beforeContent: Record<string, unknown> | string;
  afterContent: Record<string, unknown> | string;
  fromRevision?: number;
  toRevision?: number;
  decisions?: Record<string, 'accepted' | 'rejected'>;
  onDecide?: (key: string, decision: 'accepted' | 'rejected') => void;
}

function toText(value: unknown): string {
  if (typeof value === 'string') return value;
  if (value === null || value === undefined) return '';
  return JSON.stringify(value, null, 2);
}

function computeFieldDiffs(beforeObj: Record<string, unknown>, afterObj: Record<string, unknown>): FieldDiffEntry[] {
  const keys = Array.from(new Set([...Object.keys(beforeObj), ...Object.keys(afterObj)]));
  return keys
    .map((key) => ({
      key,
      field: key,
      before: toText(beforeObj[key]),
      after: toText(afterObj[key]),
    }))
    .filter((entry) => entry.before !== entry.after);
}

export function ArtifactDiff({
  artifactType,
  beforeContent,
  afterContent,
  fromRevision = 1,
  toRevision = 2,
  decisions = {},
  onDecide,
}: ArtifactDiffProps) {
  const isCodeArtifact = artifactType === 'script' || artifactType === 'markdown' || typeof beforeContent === 'string';
  if (isCodeArtifact) {
    const beforeCode = typeof beforeContent === 'string'
      ? beforeContent
      : String((beforeContent as { content?: string }).content ?? toText(beforeContent));
    const afterCode = typeof afterContent === 'string'
      ? afterContent
      : String((afterContent as { content?: string }).content ?? toText(afterContent));
    return (
      <CodeDiffEditor
        title={`版本差异 · v${fromRevision} → v${toRevision}`}
        language={artifactType === 'markdown' ? 'markdown' : 'python'}
        original={beforeCode}
        modified={afterCode}
        originalLabel={`v${fromRevision}`}
        modifiedLabel={`v${toRevision}`}
      />
    );
  }

  const rows = computeFieldDiffs(
    (beforeContent ?? {}) as Record<string, unknown>,
    (afterContent ?? {}) as Record<string, unknown>,
  );

  if (!rows.length) {
    return <Typography.Text type="secondary">v{fromRevision} 与 v{toRevision} 无字段差异。</Typography.Text>;
  }

  return (
    <Table<FieldDiffEntry>
      size="small"
      rowKey="key"
      pagination={false}
      dataSource={rows}
      columns={[
        { title: '变更字段', dataIndex: 'field', width: 140, render: (v: string) => <Tag>{v}</Tag> },
        {
          title: `原内容 (v${fromRevision})`,
          dataIndex: 'before',
          render: (v: string) => <div className="atp-diff-del">{v || '（空）'}</div>,
        },
        {
          title: `新内容 (v${toRevision})`,
          dataIndex: 'after',
          render: (v: string) => <div className="atp-diff-add">{v || '（空）'}</div>,
        },
        ...(onDecide
          ? [{
            title: '选择性采纳',
            key: 'decision',
            width: 150,
            render: (_: unknown, record: FieldDiffEntry) => {
              const current = decisions[record.key];
              return (
                <Space size={4}>
                  <Button
                    size="small"
                    type={current === 'accepted' ? 'primary' : 'default'}
                    icon={<CheckOutlined />}
                    onClick={() => onDecide(record.key, 'accepted')}
                  >
                    采纳
                  </Button>
                  <Button
                    size="small"
                    danger={current === 'rejected'}
                    icon={<CloseOutlined />}
                    onClick={() => onDecide(record.key, 'rejected')}
                  >
                    拒绝
                  </Button>
                </Space>
              );
            },
          }]
          : []),
      ]}
    />
  );
}
