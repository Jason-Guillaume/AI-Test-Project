/**
 * 只读结构化日志增量缓冲与级别识别纯函数模块。
 * 限制最大缓存行数（10,000 行）与总字符数（2,000,000 字符），防止大日志导致前端内存膨胀。
 */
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

export const MAX_LOG_BUFFER_LINES = 10_000;
export const MAX_LOG_BUFFER_CHARS = 2_000_000;
export const MAX_PENDING_TAIL_CHARS = 65_536;

export function createIncrementalLogBuffer(): IncrementalLogBuffer {
  return { lines: [], pendingTail: '' };
}

/** 增量切分新增日志文本：仅切分新增 chunk + 末尾未换行残片，避免每次轮询全量 split('\n')。 */
export function appendLogChunk(
  buffer: IncrementalLogBuffer,
  chunk: string,
  maxLines = MAX_LOG_BUFFER_LINES,
  maxChars = MAX_LOG_BUFFER_CHARS,
): IncrementalLogBuffer {
  if (!chunk) return buffer;
  const combined = buffer.pendingTail + chunk;
  const parts = combined.split(/\r?\n/);
  const nextTail = parts.pop() ?? '';
  const added: LogLineItem[] = [];
  for (const part of parts) {
    if (part.length > 0) added.push({ message: part });
  }
  const lines = added.length > 0 ? [...buffer.lines, ...added] : buffer.lines;
  const boundedTail = nextTail.slice(-Math.min(MAX_PENDING_TAIL_CHARS, maxChars));
  let start = lines.length;
  let remaining = Math.max(0, maxChars - boundedTail.length);
  while (start > 0 && lines.length - start < maxLines && lines[start - 1].message.length <= remaining) {
    remaining -= lines[--start].message.length;
  }
  return {
    lines: start ? lines.slice(start) : lines,
    pendingTail: boundedTail,
  };
}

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
