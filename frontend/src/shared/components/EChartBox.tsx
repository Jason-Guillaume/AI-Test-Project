/**
 * 统一 ECharts 响应式图表容器：自动监听尺寸变化并安全销毁实例。
 */
import * as echarts from 'echarts';
import { useEffect, useRef } from 'react';

export interface EChartBoxProps {
  option: echarts.EChartsOption;
  height?: number;
}

export function EChartBox({ option, height = 260 }: EChartBoxProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const instance = echarts.init(el);
    chartRef.current = instance;
    instance.setOption(option);

    const observer = new ResizeObserver(() => {
      instance.resize();
    });
    observer.observe(el);

    return () => {
      observer.disconnect();
      instance.dispose();
      chartRef.current = null;
    };
  }, [option]);

  return <div ref={containerRef} style={{ width: '100%', height }} />;
}
