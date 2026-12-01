/**
 * 统一页面容器（基于 Ant Design ProComponents PageContainer）。
 */
import React from 'react';
import { PageContainer } from '@ant-design/pro-components';

interface PageShellProps {
  title: string;
  subTitle?: string;
  extra?: React.ReactNode[];
  children: React.ReactNode;
}

export function PageShell({ title, subTitle, extra, children }: PageShellProps) {
  return (
    <PageContainer
      header={{
        title,
        subTitle,
        extra,
      }}
    >
      {children}
    </PageContainer>
  );
}
