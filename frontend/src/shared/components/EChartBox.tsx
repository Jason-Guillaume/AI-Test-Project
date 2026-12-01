import { BarChart, LineChart } from 'echarts/charts';
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components';
import { init, use as registerComponents, type EChartsType } from 'echarts/core';
import { CanvasRenderer } from 'echarts/renderers';
import type { EChartsOption } from 'echarts';
import { useEffect, useRef } from 'react';
import { usePlatformTheme } from '@/app/ThemeProvider';
import { colorsFor, design } from '@/app/designTokens';

registerComponents([BarChart, LineChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer]);

export function EChartBox({ option, height = 260 }: { option: EChartsOption; height?: number }) {
  const { mode } = usePlatformTheme();
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<EChartsType | null>(null);

  useEffect(() => {
    const node = containerRef.current;
    if (!node) return;
    const chart = init(node, mode === 'dark' ? 'dark' : undefined);
    chartRef.current = chart;
    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(node);
    return () => {
      observer.disconnect();
      chart.dispose();
      chartRef.current = null;
    };
  }, [mode]);

  useEffect(() => {
    const c = colorsFor(mode);
    chartRef.current?.setOption({
      backgroundColor: 'transparent',
      color: [c.brand, c.danger, c.info, c.warning],
      textStyle: { color: c.secondary, fontFamily: design.font.sans },
      ...option,
    }, { notMerge: true });
  }, [mode, option]);

  return <div ref={containerRef} style={{ width: '100%', height }} />;
}
