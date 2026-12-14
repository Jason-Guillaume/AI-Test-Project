/**
 * 安全 Markdown 与规范化文本渲染器：
 * 1. 严格禁用原始 HTML（skipHtml，禁止 rehype-raw）。
 * 2. 拦截 javascript:/data:/vbscript: 等危险协议链接。
 * 3. 禁止自动加载任意远程图片，改为显式安全占位提示，防止外链追踪与 SSRF/隐私泄露。
 * 4. 适配中英文混排、表格、长代码块防横向溢出，完全使用 --atp-* 主题变量。
 */
import { PictureOutlined, WarningOutlined } from '@ant-design/icons';
import { Tooltip } from 'antd';
import type { Components } from 'react-markdown';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

interface Props {
  content: string;
  compact?: boolean;
}

const SAFE_PROTOCOLS = new Set(['http:', 'https:', 'mailto:']);

function isSafeHref(rawHref?: string): boolean {
  if (!rawHref) return false;
  const trimmed = rawHref.trim();
  if (!trimmed) return false;
  if (trimmed.startsWith('#') || trimmed.startsWith('/')) return true;
  try {
    const parsed = new URL(trimmed, 'https://placeholder.local');
    return SAFE_PROTOCOLS.has(parsed.protocol.toLowerCase());
  } catch {
    return false;
  }
}

function safeUrlTransform(url: string): string {
  return isSafeHref(url) ? url : '';
}

const SAFE_COMPONENTS: Components = {
  a: ({ href, children }) => {
    if (!isSafeHref(href)) {
      return (
        <Tooltip title="已拦截不安全链接协议">
          <span
            style={{
              color: 'var(--atp-warning)',
              textDecoration: 'line-through',
              cursor: 'not-allowed',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 4,
            }}
          >
            <WarningOutlined />
            {children}
          </span>
        </Tooltip>
      );
    }
    const isExternal = Boolean(href && /^https?:\/\//i.test(href.trim()));
    return (
      <a
        href={href}
        target={isExternal ? '_blank' : undefined}
        rel={isExternal ? 'noopener noreferrer nofollow' : undefined}
        style={{ color: 'var(--atp-brand)', wordBreak: 'break-word' }}
      >
        {children}
      </a>
    );
  },
  img: ({ alt, src }) => {
    const label = alt?.trim() || '未命名图片';
    const safeSrc = src ? src.slice(0, 120) : '未知来源';
    return (
      <span
        role="note"
        aria-label={`已阻止远程图片自动加载：${label}`}
        style={{
          display: 'inline-flex',
          alignItems: 'center',
          gap: 6,
          padding: '6px 10px',
          margin: '4px 0',
          borderRadius: 'var(--atp-radius-md)',
          background: 'var(--atp-subtle)',
          border: '1px dashed var(--atp-borderStrong)',
          color: 'var(--atp-secondary)',
          fontSize: 12,
          maxWidth: '100%',
          overflowWrap: 'anywhere',
        }}
      >
        <PictureOutlined style={{ color: 'var(--atp-muted)', flexShrink: 0 }} />
        <span>
          已拦截外链图片自动加载：{label}（{safeSrc}）
        </span>
      </span>
    );
  },
  table: ({ children }) => (
    <div style={{ width: '100%', overflowX: 'auto', margin: '8px 0' }}>
      <table
        style={{
          width: '100%',
          borderCollapse: 'collapse',
          border: '1px solid var(--atp-border)',
          fontSize: 13,
        }}
      >
        {children}
      </table>
    </div>
  ),
  th: ({ children }) => (
    <th
      style={{
        padding: '6px 10px',
        textAlign: 'left',
        background: 'var(--atp-subtle)',
        border: '1px solid var(--atp-border)',
        color: 'var(--atp-text)',
        fontWeight: 600,
        whiteSpace: 'nowrap',
      }}
    >
      {children}
    </th>
  ),
  td: ({ children }) => (
    <td
      style={{
        padding: '6px 10px',
        border: '1px solid var(--atp-border)',
        color: 'var(--atp-text)',
        wordBreak: 'break-word',
      }}
    >
      {children}
    </td>
  ),
  pre: ({ children }) => (
    <pre
      style={{
        margin: '8px 0',
        padding: '10px 12px',
        borderRadius: 'var(--atp-radius-md)',
        background: 'var(--atp-subtle)',
        border: '1px solid var(--atp-border)',
        overflowX: 'auto',
        fontFamily: 'var(--atp-font-mono)',
        fontSize: 12.5,
        lineHeight: 1.55,
        color: 'var(--atp-text)',
      }}
    >
      {children}
    </pre>
  ),
  code: ({ className, children }) => {
    const isBlock = Boolean(className);
    if (isBlock) {
      return <code style={{ fontFamily: 'var(--atp-font-mono)' }}>{children}</code>;
    }
    return (
      <code
        style={{
          padding: '1px 5px',
          borderRadius: 'var(--atp-radius-sm)',
          background: 'var(--atp-subtle)',
          border: '1px solid var(--atp-border)',
          fontFamily: 'var(--atp-font-mono)',
          fontSize: '0.9em',
          wordBreak: 'break-word',
        }}
      >
        {children}
      </code>
    );
  },
  blockquote: ({ children }) => (
    <blockquote
      style={{
        margin: '8px 0',
        padding: '6px 12px',
        borderInlineStart: '3px solid var(--atp-brand)',
        background: 'var(--atp-subtle)',
        color: 'var(--atp-secondary)',
        borderRadius: '0 var(--atp-radius-sm) var(--atp-radius-sm) 0',
      }}
    >
      {children}
    </blockquote>
  ),
};

export function SafeMarkdownView({ content, compact = false }: Props) {
  return (
    <div
      style={{
        color: 'var(--atp-text)',
        fontSize: compact ? 13 : 13.5,
        lineHeight: compact ? 1.6 : 1.75,
        overflowWrap: 'anywhere',
        wordBreak: 'break-word',
        minWidth: 0,
      }}
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        skipHtml
        urlTransform={safeUrlTransform}
        components={SAFE_COMPONENTS}
      >
        {content || ''}
      </ReactMarkdown>
    </div>
  );
}
