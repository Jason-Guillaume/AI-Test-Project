import type { ReactNode } from 'react';

export interface PageHeaderProps {
  title: string;
  subtitle?: string;
  tags?: ReactNode;
  extra?: ReactNode;
}

export function PageHeader({ title, subtitle, tags, extra }: PageHeaderProps) {
  return (
    <header className="atp-page-header">
      <div className="atp-page-intro">
        <div className="atp-page-title"><h1>{title}</h1>{tags}</div>
        {subtitle && <p>{subtitle}</p>}
      </div>
      {extra && <div className="atp-page-actions">{extra}</div>}
    </header>
  );
}
