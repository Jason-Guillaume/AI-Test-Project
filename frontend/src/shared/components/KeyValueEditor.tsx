/**
 * 可视化 Key-Value 键值对编辑器：支持逐行启用/禁用、变量占位符快捷插入、
 * 批量 Key: Value 粘贴导入，以及表格与 JSON 双视图可逆切换。
 */
import { DeleteOutlined, ImportOutlined, PlusOutlined } from '@ant-design/icons';
import { Alert, Button, Checkbox, Dropdown, Input, Modal, Segmented, Space, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

interface KvRow {
  uid: string;
  enabled: boolean;
  key: string;
  value: string;
}

let rowSeq = 1;
const nextUid = () => `kv-${rowSeq++}`;

const recordToRows = (record: Record<string, string>): KvRow[] =>
  Object.entries(record ?? {}).map(([key, value]) => ({ uid: nextUid(), enabled: true, key, value: String(value ?? '') }));

const rowsToRecord = (rows: KvRow[]): Record<string, string> => {
  const out: Record<string, string> = {};
  for (const row of rows) {
    if (row.enabled && row.key.trim()) out[row.key.trim()] = row.value;
  }
  return out;
};

function parseRecordJson(text: string): Record<string, string> | null {
  const parsed = safeJsonParse<Record<string, unknown>>(text || '{}');
  if (!parsed.ok || typeof parsed.data !== 'object' || parsed.data === null || Array.isArray(parsed.data)) return null;
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(parsed.data)) out[k] = typeof v === 'string' ? v : JSON.stringify(v);
  return out;
}

export function KeyValueEditor({
  value,
  onChange,
  keyPlaceholder = '参数名 / Header 名',
  valuePlaceholder = '参数值（支持 {{变量}}）',
  variableHints = [],
}: {
  value: Record<string, string>;
  onChange: (next: Record<string, string>) => void;
  keyPlaceholder?: string;
  valuePlaceholder?: string;
  variableHints?: string[];
}) {
  const [mode, setMode] = useState<'table' | 'json'>('table');
  const [rows, setRows] = useState<KvRow[]>(() => recordToRows(value));
  const [jsonDraft, setJsonDraft] = useState(() => safeJsonStringify(value));
  const [jsonError, setJsonError] = useState<string | null>(null);
  const [bulkOpen, setBulkOpen] = useState(false);
  const [bulkText, setBulkText] = useState('');

  const serializedExternal = JSON.stringify(value ?? {});
  useEffect(() => {
    if (serializedExternal !== JSON.stringify(rowsToRecord(rows))) {
      setRows(recordToRows(value ?? {}));
      setJsonDraft(safeJsonStringify(value ?? {}));
      setJsonError(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [serializedExternal]);

  const commitRows = (nextRows: KvRow[]) => {
    setRows(nextRows);
    const rec = rowsToRecord(nextRows);
    setJsonDraft(safeJsonStringify(rec));
    onChange(rec);
  };

  const handleSwitchMode = (nextMode: 'table' | 'json') => {
    if (nextMode === 'json') {
      setJsonDraft(safeJsonStringify(rowsToRecord(rows)));
      setJsonError(null);
      setMode('json');
      return;
    }
    const normalized = parseRecordJson(jsonDraft);
    if (!normalized) {
      setJsonError('请输入合法的 JSON 对象后再切换回表格视图');
      return;
    }
    setJsonError(null);
    commitRows(recordToRows(normalized));
    setMode('table');
  };

  const handleJsonChange = (text: string) => {
    setJsonDraft(text);
    const normalized = parseRecordJson(text);
    if (!normalized) {
      setJsonError('JSON 格式无效，修改将在语法合法后生效');
      return;
    }
    setJsonError(null);
    setRows(recordToRows(normalized));
    onChange(normalized);
  };

  const handleBulkImport = () => {
    const imported: KvRow[] = [];
    for (const rawLine of bulkText.split(/\r?\n/)) {
      const line = rawLine.trim();
      const sepIdx = line.includes(':') ? line.indexOf(':') : line.indexOf('=');
      if (sepIdx <= 0) continue;
      const k = line.slice(0, sepIdx).trim();
      if (k) imported.push({ uid: nextUid(), enabled: true, key: k, value: line.slice(sepIdx + 1).trim() });
    }
    if (imported.length > 0) commitRows([...rows, ...imported]);
    setBulkText('');
    setBulkOpen(false);
  };

  const disabledCount = rows.filter((r) => !r.enabled && r.key.trim()).length;
  const varItems = (variableHints.length ? variableHints : ['base_url', 'token', 'user_id']).map((v) => ({
    key: v,
    label: `{{${v}}}`,
  }));

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={8}>
      <Space style={{ width: '100%', justifyContent: 'space-between' }} wrap>
        <Segmented
          size="small"
          value={mode}
          onChange={(v) => handleSwitchMode(v as 'table' | 'json')}
          options={[{ label: '表格视图', value: 'table' }, { label: 'JSON 视图', value: 'json' }]}
        />
        {mode === 'table' ? (
          <Space size={6}>
            <Button size="small" icon={<ImportOutlined />} onClick={() => setBulkOpen(true)}>批量粘贴</Button>
            <Button size="small" icon={<PlusOutlined />} onClick={() => commitRows([...rows, { uid: nextUid(), enabled: true, key: '', value: '' }])}>
              添加一行
            </Button>
          </Space>
        ) : null}
      </Space>

      {mode === 'table' ? (
        <Space direction="vertical" style={{ width: '100%' }} size={6}>
          {disabledCount > 0 ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              当前有 {disabledCount} 项已取消勾选（发送与切换 JSON 视图时将忽略禁用项）
            </Typography.Text>
          ) : null}
          {rows.length === 0 ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              暂无条目，点击「添加一行」或「批量粘贴」录入参数
            </Typography.Text>
          ) : (
            rows.map((row) => (
              <div key={row.uid} style={{ display: 'grid', gridTemplateColumns: '24px 1fr 1fr auto 28px', gap: 6, alignItems: 'center' }}>
                <Checkbox
                  aria-label={`启用 ${row.key || '参数'}`}
                  checked={row.enabled}
                  onChange={(e) => commitRows(rows.map((r) => (r.uid === row.uid ? { ...r, enabled: e.target.checked } : r)))}
                />
                <Input
                  size="small"
                  placeholder={keyPlaceholder}
                  value={row.key}
                  onChange={(e) => commitRows(rows.map((r) => (r.uid === row.uid ? { ...r, key: e.target.value } : r)))}
                />
                <Input
                  size="small"
                  placeholder={valuePlaceholder}
                  value={row.value}
                  onChange={(e) => commitRows(rows.map((r) => (r.uid === row.uid ? { ...r, value: e.target.value } : r)))}
                />
                <Dropdown
                  menu={{
                    items: varItems,
                    onClick: ({ key }) =>
                      commitRows(rows.map((r) => (r.uid === row.uid ? { ...r, value: `${r.value}{{${key}}}` } : r))),
                  }}
                >
                  <Button size="small" type="dashed">{'{{变量}}'}</Button>
                </Dropdown>
                <Button size="small" type="text" danger aria-label="删除此行" icon={<DeleteOutlined />}
                  onClick={() => commitRows(rows.filter((r) => r.uid !== row.uid))} />
              </div>
            ))
          )}
        </Space>
      ) : (
        <Space direction="vertical" style={{ width: '100%' }} size={6}>
          {jsonError ? <Alert type="warning" showIcon message={jsonError} /> : null}
          <CodeEditor language="json" height={170} value={jsonDraft} onChange={handleJsonChange} />
        </Space>
      )}

      <Modal title="批量粘贴参数（每行一条 Key: Value 或 Key=Value）" open={bulkOpen}
        onCancel={() => setBulkOpen(false)} onOk={handleBulkImport} okText="追加到表格" destroyOnHidden>
        <Input.TextArea rows={6} value={bulkText} onChange={(e) => setBulkText(e.target.value)}
          placeholder={'Content-Type: application/json\nX-Trace-Id: {{trace_id}}'} />
      </Modal>
    </Space>
  );
}
