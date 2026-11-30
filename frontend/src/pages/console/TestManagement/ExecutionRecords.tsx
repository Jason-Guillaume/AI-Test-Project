// 统一执行记录入口。各页签继续使用自己的列表、详情和报告接口。
import { Tabs } from 'antd';
import { lazy, Suspense } from 'react';
import { useSearchParams } from 'react-router-dom';
import { LoadingState } from '@/shared/ui/PageState';

const AutomationHistory = lazy(() => import('@/pages/console/AutomationCenter/History').then((page) => ({ default: page.ConsoleAutomationHistoryPage })));
const PlatformHistory = lazy(() => import('./ExecutionHistory').then((page) => ({ default: page.ConsoleExecutionHistoryPage })));

/** 通过 URL 选择记录类型，切换时清除上一类型的运行编号。 */
export function ConsoleExecutionRecordsPage() {
  const [params, setParams] = useSearchParams();
  return <Tabs
    className="console-workspace-tabs"
    activeKey={params.get('tab') === 'automation' ? 'automation' : 'platform'}
    destroyOnHidden
    onChange={(tab) => {
      const projectId = params.get('projectId');
      setParams(projectId ? { tab, projectId } : { tab });
    }}
    items={[
      { key: 'platform', label: '平台用例', children: <Suspense fallback={<LoadingState />}><PlatformHistory /></Suspense> },
      { key: 'automation', label: '自动化脚本', children: <Suspense fallback={<LoadingState />}><AutomationHistory /></Suspense> },
    ]}
  />;
}
