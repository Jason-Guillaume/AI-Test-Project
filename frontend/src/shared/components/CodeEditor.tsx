/**
 * 统一代码与配置编辑器组件（基于 Monaco Editor）。
 * 支持 JSON/YAML/Plaintext 语法高亮、一键格式化、一键复制与语法错误提示。
 */
import { CopyOutlined, FormatPainterOutlined } from '@ant-design/icons';
import Editor from '@monaco-editor/react';
import { App, Button, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { safeJsonParse } from '@/shared/lib/formatters';

export interface CodeEditorProps {
  value: string;
  onChange?: (next: string) => void;
  language?: 'json' | 'yaml' | 'plaintext' | 'javascript' | 'shell';
  height?: number | string;
  readOnly?: boolean;
  title?: string;
}

export function CodeEditor({
  value,
  onChange,
  language = 'json',
  height = 240,
  readOnly = false,
  title,
}: CodeEditorProps) {
  const { message } = App.useApp();
  const [parseError, setParseError] = useState<string | null>(null);

  const handleFormat = () => {
    if (language !== 'json') {
      message.info('当前仅支持 JSON 一键格式化');
      return;
    }
    const parsed = safeJsonParse(value);
    if (!parsed.ok) {
      setParseError(parsed.error);
      message.error(`JSON 格式错误：${parsed.error}`);
      return;
    }
    setParseError(null);
    onChange?.(JSON.stringify(parsed.data, null, 2));
    message.success('已完成 JSON 格式化');
  };

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      message.success('已复制到剪贴板');
    } catch {
      message.warning('当前浏览器环境不允许自动复制');
    }
  };

  return (
    <div style={{ border: '1px solid #e2e8f0', borderRadius: 6, overflow: 'hidden', background: '#fff' }}>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          padding: '6px 10px',
          background: '#f8fafc',
          borderBottom: '1px solid #e2e8f0',
        }}
      >
        <Space size={8}>
          {title ? <Typography.Text strong style={{ fontSize: 12 }}>{title}</Typography.Text> : null}
          <Tag style={{ margin: 0, fontSize: 11 }}>{language.toUpperCase()}</Tag>
          {parseError ? (
            <Typography.Text type="danger" style={{ fontSize: 12 }}>
              {parseError}
            </Typography.Text>
          ) : null}
        </Space>
        <Space size={4}>
          {!readOnly && language === 'json' ? (
            <Button size="small" type="text" icon={<FormatPainterOutlined />} onClick={handleFormat}>
              格式化
            </Button>
          ) : null}
          <Button size="small" type="text" icon={<CopyOutlined />} onClick={() => void handleCopy()}>
            复制
          </Button>
        </Space>
      </div>
      <Editor
        height={height}
        language={language}
        value={value}
        onChange={(next) => {
          setParseError(null);
          onChange?.(next ?? '');
        }}
        options={{
          readOnly,
          minimap: { enabled: false },
          fontSize: 12.5,
          lineNumbersMinChars: 3,
          scrollBeyondLastLine: false,
          wordWrap: 'on',
          automaticLayout: true,
          tabSize: 2,
        }}
      />
    </div>
  );
}
