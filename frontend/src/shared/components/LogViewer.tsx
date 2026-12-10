/**
 * 只读结构化日志查看器：支持关键字检索、日志级别过滤、行号与复制。
 * 严格禁止提供宿主机交互式 Shell 能力，仅用于流水线与测试执行日志只读展示。
 */
import { CopyOutlined, SearchOutlined } from '@ant-design/icons';
import { App, Button, Input, Select, Space } from 'antd';
import { useEffect, useMemo, useRef, useState } from 'react';

export interface LogLineItem {
  timestamp?: string;
  level?: 'INFO' | 'WARN' | 'ERROR' | 'DEBUG';
  message: string;
}

const LEVEL_COLORS: Record<string, string> = {
  INFO: 'var(--atp-info)',
  WARN: 'var(--atp-warning)',
  ERROR: 'var(--atp-danger)',
  DEBUG: 'var(--atp-muted)',
};

export function LogViewer({
  lines,
  height = 280,
  autoFollow = false,
}: {
  lines: LogLineItem[];
  height?: number;
  autoFollow?: boolean;
}) {
  const { message } = App.useApp();
  const [keyword, setKeyword] = useState('');
  const [level, setLevel] = useState<string>('ALL');
  const containerRef = useRef<HTMLDivElement | null>(null);
  const pinnedBottomRef = useRef(true);

  const filtered = useMemo(() => {
    return lines.filter((item) => {
      if (level !== 'ALL' && (item.level ?? 'INFO') !== level) return false;
      if (keyword.trim() && !item.message.toLowerCase().includes(keyword.toLowerCase())) return false;
      return true;
    });
  }, [lines, keyword, level]);

  useEffect(() => {
    if (!autoFollow || !pinnedBottomRef.current) return;
    const el = containerRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [autoFollow, filtered.length, lines]);

  const handleScroll = () => {
    const el = containerRef.current;
    if (!el) return;
    pinnedBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 24;
  };

  const handleCopy = async () => {
    const text = filtered
      .map((l, idx) => `${idx + 1}. [${l.level ?? 'INFO'}] ${l.timestamp ?? ''} ${l.message}`)
      .join('\n');
    try {
      await navigator.clipboard.writeText(text);
      message.success('日志已复制');
    } catch {
      message.warning('复制失败');
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <Space wrap style={{ justifyContent: 'space-between', width: '100%' }}>
        <Space size={8}>
          <Input
            size="small"
            allowClear
            prefix={<SearchOutlined />}
            placeholder="过滤日志关键字"
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            style={{ width: 220 }}
          />
          <Select
            size="small"
            value={level}
            onChange={setLevel}
            style={{ width: 110 }}
            options={[
              { value: 'ALL', label: '全部级别' },
              { value: 'INFO', label: 'INFO' },
              { value: 'WARN', label: 'WARN' },
              { value: 'ERROR', label: 'ERROR' },
              { value: 'DEBUG', label: 'DEBUG' },
            ]}
          />
        </Space>
        <Button size="small" icon={<CopyOutlined />} onClick={() => void handleCopy()}>
          复制日志
        </Button>
      </Space>
      <div ref={containerRef} onScroll={handleScroll} className="atp-log-viewer" style={{ height }}>
        {filtered.length === 0 ? (
          <div style={{ color: 'var(--atp-muted)' }}>暂无匹配的日志输出</div>
        ) : (
          filtered.map((item, idx) => (
            <div key={idx} className="atp-log-line">
              <span style={{ color: 'var(--atp-secondary)', minWidth: 28, textAlign: 'right', userSelect: 'none' }}>
                {idx + 1}
              </span>
              {item.timestamp ? <span style={{ color: 'var(--atp-muted)' }}>{item.timestamp}</span> : null}
              <span style={{ color: LEVEL_COLORS[item.level ?? 'INFO'] ?? 'var(--atp-info)', fontWeight: 600 }}>
                [{item.level ?? 'INFO'}]
              </span>
              <span>{item.message}</span>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
