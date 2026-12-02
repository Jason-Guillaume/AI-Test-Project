/**
 * 统一代码差异对比编辑器（基于 Monaco DiffEditor，本地静态包零外链）。
 */
import { FullscreenExitOutlined, FullscreenOutlined } from '@ant-design/icons';
import { DiffEditor } from '@monaco-editor/react';
import { Button, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { usePlatformTheme } from '@/app/ThemeProvider';
import { design } from '@/app/designTokens';
import type { SupportedCodeLanguage } from './CodeEditor';

export interface CodeDiffEditorProps {
  original: string;
  modified: string;
  language?: SupportedCodeLanguage;
  height?: number | string;
  title?: string;
  originalLabel?: string;
  modifiedLabel?: string;
}

export function CodeDiffEditor({
  original,
  modified,
  language = 'python',
  height = 300,
  title = '版本差异对比',
  originalLabel = '原版本',
  modifiedLabel = '建议/修改后',
}: CodeDiffEditorProps) {
  const { mode } = usePlatformTheme();
  const [maximized, setMaximized] = useState(false);

  return (
    <div className="atp-code-editor">
      <div className="atp-code-toolbar">
        <Space size={8} wrap>
          <Typography.Text strong style={{ fontSize: 12 }}>{title}</Typography.Text>
          <Tag style={{ margin: 0, fontSize: 11 }}>{language.toUpperCase()}</Tag>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {originalLabel} → {modifiedLabel}
          </Typography.Text>
        </Space>
        <Button
          size="small"
          type="text"
          icon={maximized ? <FullscreenExitOutlined /> : <FullscreenOutlined />}
          onClick={() => setMaximized((prev) => !prev)}
        >
          {maximized ? '还原' : '放大'}
        </Button>
      </div>
      <DiffEditor
        theme={mode === 'dark' ? 'vs-dark' : 'light'}
        loading="正在加载差异编辑器…"
        height={maximized ? '68vh' : height}
        language={language}
        original={original}
        modified={modified}
        options={{
          readOnly: true,
          renderSideBySide: true,
          minimap: { enabled: false },
          fontSize: design.size.code,
          fontFamily: design.font.mono,
          scrollBeyondLastLine: false,
          automaticLayout: true,
        }}
      />
    </div>
  );
}
