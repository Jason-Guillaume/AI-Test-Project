/**
 * 跨页面通用格式化工具：时间、耗时、文件大小与安全 JSON 序列化。
 */
import dayjs from 'dayjs';

export function formatDateTime(value?: string | null, fallback = '-'): string {
  if (!value) return fallback;
  const parsed = dayjs(value);
  return parsed.isValid() ? parsed.format('YYYY-MM-DD HH:mm:ss') : value;
}

export function formatDuration(ms?: number | null): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return '-';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(2)} s`;
  const min = Math.floor(ms / 60_000);
  const sec = ((ms % 60_000) / 1000).toFixed(1);
  return `${min}m ${sec}s`;
}

export function formatBytes(bytes?: number | null): string {
  if (bytes === null || bytes === undefined || bytes < 0) return '-';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function safeJsonStringify(value: unknown, spaces = 2): string {
  if (value === undefined || value === null) return '';
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, spaces);
  } catch {
    return String(value);
  }
}

export function safeJsonParse<T = unknown>(text: string): { ok: true; data: T } | { ok: false; error: string } {
  try {
    const parsed = JSON.parse(text) as T;
    return { ok: true, data: parsed };
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : 'JSON 解析失败' };
  }
}
