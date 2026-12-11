/**
 * 只读结构化日志查看器：支持增量切行、虚拟滚动（恒定 40~60 行 DOM）、关键字检索、
 * 日志级别过滤、pytest 报错自动识别、定位首个错误与贴底自动跟随。
 * 严格禁止提供宿主机交互式 Shell 能力，仅用于流水线与测试执行日志只读展示。
 */
import { AimOutlined, CopyOutlined, SearchOutlined } from '@ant-design/icons';
import { App, Button, Input, Select, Space } from 'antd';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

export type LogLevel = 'INFO' | 'WARN' | 'ERROR' | 'DEBUG';

export interface LogLineItem {
  timestamp?: string;
  level?: LogLevel;
  message: string;
}

export interface IncrementalLogBuffer {
  lines: LogLineItem[];
  pendingTail: string;
}

export function createIncrementalLogBuffer(): IncrementalLogBuffer {
  return { lines: [], pendingTail: '' };
}

/** 增量切分新增日志文本：仅切分新增 chunk + 末尾未换行残片，避免每次轮询全量 split('\n')。 */
export function appendLogChunk(buffer: IncrementalLogBuffer, chunk: string): IncrementalLogBuffer {
  if (!chunk) return buffer;
  const combined = buffer.pendingTail + chunk;
  const parts = combined.split(/\r?\n/);
  const nextTail = parts.pop() ?? '';
  const added: LogLineItem[] = [];
  for (const part of parts) {
    if (part.length > 0) added.push({ message: part });
  }
  return {
    lines: added.length > 0 ? [...buffer.lines, ...added] : buffer.lines,
    pendingTail: nextTail,
  };
}

const ROW_HEIGHT = 24;
const OVERSCAN = 12;

const LEVEL_COLORS: Record<LogLevel, string> = {
  INFO: 'var(--atp-info)',
  WARN: 'var(--atp-warning)',
  ERROR: 'var(--atp-danger)',
  DEBUG: 'var(--atp-muted)',
};

const PYTEST_ERROR_PATTERNS: RegExp[] = [
  /ERROR at /,
  /\bFAILED\s+/,
  /Traceback \(most recent call last\):/,
  /\bAssertionError\b/,
  /^E\s{2,}/,
  /^=+\s*(?:ERRORS|FAILURES)\s*=+$/,
  /^_{3,}\s*ERROR at /,
];

export function resolveLogLevel(item: LogLineItem): LogLevel {
  if (item.level) return item.level;
  const msg = item.message;
  return PYTEST_ERROR_PATTERNS.some((pattern) => pattern.test(msg)) ? 'ERROR' : 'INFO';
}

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
  const [highlightedLine, setHighlightedLine] = useState<number | null>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const pinnedBottomRef = useRef(true);
  const highlightTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const pendingJumpRef = useRef<number | null>(null);

  const normalized = useMemo(
    () =>
      lines.map((item, idx) => ({
        ...item,
        lineNumber: idx + 1,
        resolvedLevel: resolveLogLevel(item),
      })),
    [lines],
  );

  const firstErrorLineNumber = useMemo(
    () => normalized.find((item) => item.resolvedLevel === 'ERROR')?.lineNumber ?? null,
    [normalized],
  );

  const filtered = useMemo(() => {
    const trimmed = keyword.trim().toLowerCase();
    return normalized.filter((item) => {
      if (level !== 'ALL' && item.resolvedLevel !== level) return false;
      if (trimmed && !item.message.toLowerCase().includes(trimmed)) return false;
      return true;
    });
  }, [normalized, keyword, level]);

  const totalHeight = filtered.length * ROW_HEIGHT;
  const visibleCount = Math.max(1, Math.ceil(height / ROW_HEIGHT));
  const startIndex = Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - OVERSCAN);
  const endIndex = Math.min(filtered.length, startIndex + visibleCount + OVERSCAN * 2);
  const visibleSlice = useMemo(() => filtered.slice(startIndex, endIndex), [filtered, startIndex, endIndex]);
  const offsetY = startIndex * ROW_HEIGHT;

  const scrollToLine = useCallback((lineNumber: number) => {
    const container = containerRef.current;
    if (!container) return;
    const idx = filtered.findIndex((item) => item.lineNumber === lineNumber);
    if (idx < 0) return;
    pinnedBottomRef.current = false;
    const nextTop = Math.max(0, idx * ROW_HEIGHT - Math.floor(height / 2));
    container.scrollTop = nextTop;
    setScrollTop(nextTop);
    setHighlightedLine(lineNumber);
    if (highlightTimerRef.current) clearTimeout(highlightTimerRef.current);
    highlightTimerRef.current = setTimeout(() => setHighlightedLine(null), 1800);
  }, [filtered, height]);

  useEffect(() => {
    if (pendingJumpRef.current === null) return;
    const target = pendingJumpRef.current;
    pendingJumpRef.current = null;
    scrollToLine(target);
  }, [filtered, scrollToLine]);

  useEffect(() => () => { if (highlightTimerRef.current) clearTimeout(highlightTimerRef.current); }, []);

  useEffect(() => {
    if (!autoFollow || !pinnedBottomRef.current) return;
    const el = containerRef.current;
    if (!el) return;
    const bottomTop = Math.max(0, totalHeight - height);
    el.scrollTop = bottomTop;
    setScrollTop(bottomTop);
  }, [autoFollow, totalHeight, height]);

  const handleScroll = () => {
    const el = containerRef.current;
    if (!el) return;
    setScrollTop(el.scrollTop);
    pinnedBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 24;
  };

  const handleJumpFirstError = () => {
    const visibleFirstError = filtered.find((item) => item.resolvedLevel === 'ERROR');
    if (visibleFirstError) {
      scrollToLine(visibleFirstError.lineNumber);
      return;
    }
    if (firstErrorLineNumber !== null) {
      pendingJumpRef.current = firstErrorLineNumber;
      setKeyword('');
      setLevel('ALL');
    }
  };

  const handleCopy = async () => {
    const text = filtered.map((l) => `${l.lineNumber}. [${l.resolvedLevel}] ${l.timestamp ?? ''} ${l.message}`).join('\n');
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
            size="small" allowClear prefix={<SearchOutlined />} placeholder="过滤日志关键字"
            value={keyword} onChange={(e) => setKeyword(e.target.value)} style={{ width: 220 }}
          />
          <Select
            size="small" value={level} onChange={setLevel} style={{ width: 110 }}
            options={[
              { value: 'ALL', label: '全部级别' }, { value: 'INFO', label: 'INFO' },
              { value: 'WARN', label: 'WARN' }, { value: 'ERROR', label: 'ERROR' }, { value: 'DEBUG', label: 'DEBUG' },
            ]}
          />
        </Space>
        <Space size={8}>
          <Button
            size="small" danger={firstErrorLineNumber !== null} disabled={firstErrorLineNumber === null}
            icon={<AimOutlined />} onClick={handleJumpFirstError}
          >
            定位首个错误
          </Button>
          <Button size="small" icon={<CopyOutlined />} onClick={() => void handleCopy()}>复制日志</Button>
        </Space>
      </Space>
      <div ref={containerRef} onScroll={handleScroll} className="atp-log-viewer" style={{ height, overflowY: 'auto' }}>
        {filtered.length === 0 ? (
          <div style={{ color: 'var(--atp-muted)' }}>暂无匹配的日志输出</div>
        ) : (
          <div style={{ height: totalHeight, position: 'relative' }}>
            <div style={{ transform: `translateY(${offsetY}px)`, willChange: 'transform' }}>
              {visibleSlice.map((item) => {
                const isError = item.resolvedLevel === 'ERROR';
                const isFlashing = highlightedLine === item.lineNumber;
                const rowClass = ['atp-log-line', isError ? 'atp-log-line-error' : '', isFlashing ? 'atp-log-line-flash' : '']
                  .filter(Boolean)
                  .join(' ');
                return (
                  <div
                    key={item.lineNumber}
                    data-log-line={item.lineNumber}
                    className={rowClass}
                    style={{ height: ROW_HEIGHT, lineHeight: `${ROW_HEIGHT}px`, overflow: 'hidden', whiteSpace: 'nowrap' }}
                  >
                    <span className="atp-log-line-number">{item.lineNumber}</span>
                    {item.timestamp ? <span className="atp-log-timestamp">{item.timestamp}</span> : null}
                    <span className="atp-log-level" style={{ color: LEVEL_COLORS[item.resolvedLevel] }}>
                      [{item.resolvedLevel}]
                    </span>
                    <span className={isError ? 'atp-log-content atp-log-content-error' : 'atp-log-content'}>
                      {item.message}
                    </span>
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
