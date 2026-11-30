// 测试设计与用例入口，复用各自的表格、抽屉和业务关联。
import { Tabs } from 'antd';
import { lazy, Suspense } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useConsoleScope } from '@/app/providers/ConsoleScopeProvider';
import { LoadingState } from '@/shared/ui/PageState';

const TestAssetWorkspace = lazy(() => import('./TestAssetWorkspace').then((page) => ({ default: page.TestAssetWorkspace })));
const TestCases = lazy(() => import('./TestCases').then((page) => ({ default: page.ConsoleTestCasesPage })));
const TestSuites = lazy(() => import('./TestSuites').then((page) => ({ default: page.ConsoleTestSuitesPage })));

/** 仅挂载当前工作区，URL 保留页签与用例详情深链。 */
export function ConsoleTestAssetPage() {
  const { currentProjectId } = useConsoleScope();
  const [params, setParams] = useSearchParams();
  const tab = params.get('tab');
  const active = params.has('caseId') ? 'cases' : tab === 'cases' || tab === 'suites' ? tab : 'design';
  return <Tabs
    className="console-workspace-tabs"
    activeKey={active}
    destroyOnHidden
    onChange={(key) => setParams({ tab: key })}
    items={[
      { key: 'design', label: '策略与测试点', children: <Suspense fallback={<LoadingState />}><TestAssetWorkspace key={currentProjectId ?? 'none'} /></Suspense> },
      { key: 'cases', label: '用例库', children: <Suspense fallback={<LoadingState />}><TestCases /></Suspense> },
      { key: 'suites', label: '套件', children: <Suspense fallback={<LoadingState />}><TestSuites /></Suspense> },
    ]}
  />;
}
