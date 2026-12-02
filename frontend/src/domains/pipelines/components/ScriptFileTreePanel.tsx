/**
 * 脚本工作区左侧文件树与全文搜索结果面板，及新建/重命名脚本文件弹窗。
 */
import { CodeOutlined, FolderOpenOutlined, SearchOutlined } from '@ant-design/icons';
import { Button, Card, Form, Input, List, Modal, Space, Tag, Tree, Typography } from 'antd';
import type { DataNode } from 'antd/es/tree';
import { useEffect, useMemo } from 'react';
import type { ScriptFileNode, ScriptSearchMatchOut } from '../api/scriptWorkspaceApi';
import { EmptyState, LoadingState } from '@/shared/components/StateViews';

function toTreeData(nodes: ScriptFileNode[]): DataNode[] {
  return nodes.map((node) => ({
    key: node.path,
    title: node.name,
    isLeaf: node.node_type === 'file',
    icon: node.node_type === 'dir' ? <FolderOpenOutlined /> : <CodeOutlined />,
    children: node.children?.length ? toTreeData(node.children) : undefined,
  }));
}

export interface ScriptFileTreePanelProps {
  nodes: ScriptFileNode[];
  loading: boolean;
  activePath: string | null;
  searchQuery: string;
  searchMatches: ScriptSearchMatchOut[] | null;
  searching: boolean;
  onClearSearch: () => void;
  onSelectFile: (relPath: string) => void;
}

export function ScriptFileTreePanel({
  nodes,
  loading,
  activePath,
  searchQuery,
  searchMatches,
  searching,
  onClearSearch,
  onSelectFile,
}: ScriptFileTreePanelProps) {
  const treeData = useMemo(() => toTreeData(nodes), [nodes]);

  const filePaths = useMemo(() => {
    const set = new Set<string>();
    const walk = (list: ScriptFileNode[]) => {
      for (const n of list) {
        if (n.node_type === 'file') set.add(n.path);
        if (n.children?.length) walk(n.children);
      }
    };
    walk(nodes);
    return set;
  }, [nodes]);

  return (
    <Card
      size="small"
      title={
        searchMatches ? (
          <Space size={6}>
            <SearchOutlined />
            <span>搜索结果 ({searchMatches.length})</span>
          </Space>
        ) : (
          '项目文件树'
        )
      }
      extra={
        searchMatches ? (
          <Button size="small" type="link" onClick={onClearSearch}>
            返回文件树
          </Button>
        ) : null
      }
    >
      {searching || loading ? (
        <LoadingState tip={searching ? '正在全文检索...' : '正在加载文件树...'} />
      ) : searchMatches ? (
        searchMatches.length === 0 ? (
          <EmptyState description={`未找到包含「${searchQuery}」的脚本内容`} />
        ) : (
          <List
            size="small"
            style={{ maxHeight: 540, overflow: 'auto' }}
            dataSource={searchMatches}
            renderItem={(item) => (
              <List.Item
                style={{ cursor: 'pointer', paddingInline: 4 }}
                onClick={() => onSelectFile(item.rel_path)}
              >
                <Space direction="vertical" size={2} style={{ width: '100%' }}>
                  <Space size={6}>
                    <Typography.Text strong style={{ fontSize: 12 }}>
                      {item.rel_path}
                    </Typography.Text>
                    <Tag style={{ margin: 0 }}>L{item.line_no}</Tag>
                  </Space>
                  <Typography.Text type="secondary" ellipsis style={{ fontSize: 11.5 }}>
                    {item.line_text}
                  </Typography.Text>
                </Space>
              </List.Item>
            )}
          />
        )
      ) : treeData.length === 0 ? (
        <EmptyState description="当前本地项目暂无脚本文件，可点击「新建文件」创建。" />
      ) : (
        <div style={{ maxHeight: 560, overflow: 'auto' }}>
          <Tree.DirectoryTree
            showIcon
            defaultExpandAll
            selectedKeys={activePath ? [activePath] : []}
            treeData={treeData}
            onSelect={(keys) => {
              const key = String(keys[0] ?? '');
              if (key && filePaths.has(key)) onSelectFile(key);
            }}
          />
        </div>
      )}
    </Card>
  );
}

export function ScriptFileActionModal({
  mode,
  initialPath,
  loading,
  onCancel,
  onSubmit,
}: {
  mode: 'create' | 'rename' | null;
  initialPath?: string;
  loading: boolean;
  onCancel: () => void;
  onSubmit: (relPath: string) => void;
}) {
  const [form] = Form.useForm<{ path: string }>();

  useEffect(() => {
    if (mode) {
      form.setFieldsValue({ path: mode === 'rename' ? initialPath ?? '' : '' });
    }
  }, [mode, initialPath, form]);

  return (
    <Modal
      title={mode === 'rename' ? '重命名脚本文件' : '新建脚本文件'}
      open={Boolean(mode)}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={loading}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" onFinish={(v) => onSubmit(v.path.trim())}>
        <Form.Item
          name="path"
          label="相对路径"
          rules={[{ required: true, message: '请输入文件相对路径，例如 tests/test_smoke.py' }]}
        >
          <Input placeholder="例如：tests/test_login.py 或 scripts/check.ts" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
