/**
 * 统一企业级页面头部组件：标题、描述、标签与右侧操作按钮区。
 */
import React from 'react';
import { Space, Typography } from 'antd';

export interface PageHeaderProps {
  title: string;
  subtitle?: string;
  tags?: React.ReactNode;
  extra?: React.ReactNode;
}

export function PageHeader({ title, subtitle, tags, extra }: PageHeaderProps) {
  return (
    <div className="atp-page-header">
      <div style={{ minWidth: 0 }}>
        <Space align="center" size={8} wrap>
          <Typography.Title level={4} style={{ margin: 0, fontSize: 17, fontWeight: 600 }}>
            {title}
          </Typography.Title>
          {tags}
        </Space>
        {subtitle ? (
          <Typography.Paragraph
            type="secondary"
            style={{ margin: '4px 0 0', fontSize: 12.5, lineHeight: 1.5 }}
          >
            {subtitle}
          </Typography.Paragraph>
        ) : null}
      </div>
      {extra ? (
        <Space size={8} wrap>
          {extra}
        </Space>
      ) : null}
    </div>
  );
}
