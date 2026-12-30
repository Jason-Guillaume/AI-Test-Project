import { Button, Grid, Popover, Space } from 'antd';
import type { ReactNode } from 'react';

/** 小屏保留固定入口，避免整组操作覆盖数据列。 */
export function RowActions({ name, children }: { name: string; children: ReactNode }) {
  const compact = Grid.useBreakpoint().md === false;
  if (!compact) return <Space size={2} wrap>{children}</Space>;
  return (
    <Popover trigger="click" placement="bottomRight" title={name}
      content={<Space direction="vertical">{children}</Space>}>
      <Button size="small" aria-label={`${name} 的操作`}>操作</Button>
    </Popover>
  );
}
