/**
 * 用例库左侧：业务目录树（分类归属，一条用例只属于一个目录）与执行集（可复用的选择清单，可多重引用）两个视图。
 */
import { Card, Tabs, Tree } from 'antd';
import type { DataNode } from 'antd/es/tree';
import { useMemo } from 'react';
import type { ExecutionSetOut } from '@/domains/test-management/api/executionApi';
import { ExecutionSetsPanel } from '@/domains/test-management/components/ExecutionSetsPanel';
import type { Schemas, TestSuiteOut } from '@/shared/api/types';

function buildSuiteTreeNodes(nodes: Schemas['TestSuiteTreeNode'][]): DataNode[] {
  return nodes.map((node) => ({
    key: String(node.id),
    title: `${node.name} (${node.case_count ?? 0})`,
    children: buildSuiteTreeNodes(node.children ?? []),
  }));
}

interface CaseLibrarySidebarProps {
  projectId: number;
  tree: Schemas['TestSuiteTreeNode'][];
  treeVersion: number;
  suites: TestSuiteOut[];
  totalCases: number;
  selectedSuiteId?: number;
  selectedCaseIds: number[];
  onSelectSuite: (suiteId: number | undefined) => void;
  onRunSet: (set: ExecutionSetOut) => void;
}

export function CaseLibrarySidebar({
  projectId, tree, treeVersion, suites, totalCases, selectedSuiteId, selectedCaseIds, onSelectSuite, onRunSet,
}: CaseLibrarySidebarProps) {
  const treeData = useMemo<DataNode[]>(
    () => [{ title: `全部用例 (${totalCases})`, key: 'all', children: buildSuiteTreeNodes(tree) }],
    [tree, totalCases],
  );
  return (
    <Card size="small" styles={{ body: { paddingTop: 0 } }}>
      <Tabs
        size="small"
        items={[
          {
            key: 'directory',
            label: '目录',
            children: (
              <Tree
                defaultExpandAll
                key={treeVersion}
                selectedKeys={[selectedSuiteId ? String(selectedSuiteId) : 'all']}
                treeData={treeData}
                onSelect={(keys) => {
                  const key = String(keys[0] ?? 'all');
                  onSelectSuite(key === 'all' ? undefined : Number(key));
                }}
              />
            ),
          },
          {
            key: 'sets',
            label: '执行集',
            children: <ExecutionSetsPanel projectId={projectId} suites={suites} selectedCaseIds={selectedCaseIds} onRun={onRunSet} />,
          },
        ]}
      />
    </Card>
  );
}
