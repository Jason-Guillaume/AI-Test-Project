import { Children, type ReactNode } from 'react';
import { Panel, PanelGroup, PanelResizeHandle } from 'react-resizable-panels';
import { Grid } from 'antd';

export function SplitWorkspace({
  children,
  sizes,
  minimums,
  label,
  wide = false,
  storageKey,
}: {
  children: ReactNode;
  sizes: number[];
  minimums: number[];
  label: string;
  wide?: boolean;
  storageKey?: string;
}) {
  const { xl, xxl } = Grid.useBreakpoint();
  const panels = Children.toArray(children);
  if (!(wide ? xxl : xl)) return <div className="atp-stacked-workspace">{children}</div>;

  return (
    <PanelGroup direction="horizontal" autoSaveId={storageKey} className="atp-workspace-panels">
      {panels.flatMap((panel, index) => [
        index === 0 ? null : (
          <PanelResizeHandle
            key={`handle-${index}`}
            className="atp-panel-handle"
            aria-label={label}
          />
        ),
        <Panel
          key={`panel-${index}`}
          defaultSize={sizes[index]}
          minSize={minimums[index]}
          collapsible={index !== 1}
          className="atp-workspace-panel"
        >
          {panel}
        </Panel>,
      ])}
    </PanelGroup>
  );
}
