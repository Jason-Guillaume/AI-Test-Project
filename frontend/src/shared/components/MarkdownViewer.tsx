/**
 * 统一 Markdown 渲染组件（基于 react-markdown + remark-gfm），用于 Agent 回复、知识切片与报告摘要。
 */
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

export function MarkdownViewer({ content }: { content: string }) {
  return (
    <div className="atp-markdown">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{content || ''}</ReactMarkdown>
    </div>
  );
}
