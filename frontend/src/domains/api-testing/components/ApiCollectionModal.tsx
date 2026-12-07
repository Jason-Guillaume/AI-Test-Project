/**
 * 接口目录新建与编辑弹窗组件：支持预设父目录，并在编辑时排除自身及子孙节点、按层级展示路径与缩进。
 */
import { Form, Input, Modal, Select } from 'antd';
import { useEffect, useMemo } from 'react';
import type { ApiCollectionOut } from '@/shared/api/types';

interface ParentOption {
  value: number;
  label: string;
  name: string;
  depth: number;
}

interface ApiCollectionModalProps {
  open: boolean;
  mode: 'create' | 'edit';
  target?: ApiCollectionOut;
  defaultParentId?: number;
  collections: ApiCollectionOut[];
  loading: boolean;
  onCancel: () => void;
  onSubmit: (values: { name: string; parent_id?: number; description?: string }) => void;
}

function collectDescendantIds(childrenMap: Map<number | null, ApiCollectionOut[]>, rootId: number): Set<number> {
  const excluded = new Set<number>([rootId]);
  const queue: number[] = [rootId];
  while (queue.length > 0) {
    const current = queue.shift()!;
    for (const child of childrenMap.get(current) ?? []) {
      if (!excluded.has(child.id)) {
        excluded.add(child.id);
        queue.push(child.id);
      }
    }
  }
  return excluded;
}

function buildParentOptions(collections: ApiCollectionOut[], excludeId?: number): ParentOption[] {
  const byId = new Map<number, ApiCollectionOut>();
  const childrenMap = new Map<number | null, ApiCollectionOut[]>();
  for (const col of collections) {
    byId.set(col.id, col);
    const parentKey = col.parent_id ?? null;
    const list = childrenMap.get(parentKey) ?? [];
    list.push(col);
    childrenMap.set(parentKey, list);
  }

  const excluded = excludeId !== undefined ? collectDescendantIds(childrenMap, excludeId) : new Set<number>();
  const visited = new Set<number>();
  const options: ParentOption[] = [];

  const visit = (node: ApiCollectionOut, depth: number, pathParts: string[]) => {
    if (visited.has(node.id) || excluded.has(node.id)) return;
    visited.add(node.id);
    const nextPath = [...pathParts, node.name];
    options.push({ value: node.id, label: nextPath.join(' / '), name: node.name, depth });
    for (const child of childrenMap.get(node.id) ?? []) {
      visit(child, depth + 1, nextPath);
    }
  };

  for (const col of collections) {
    if (col.parent_id == null || !byId.has(col.parent_id)) {
      visit(col, 0, []);
    }
  }
  return options;
}

export function ApiCollectionModal({
  open,
  mode,
  target,
  defaultParentId,
  collections,
  loading,
  onCancel,
  onSubmit,
}: ApiCollectionModalProps) {
  const [form] = Form.useForm();

  const parentOptions = useMemo(
    () => buildParentOptions(collections, mode === 'edit' ? target?.id : undefined),
    [collections, mode, target?.id],
  );

  useEffect(() => {
    if (!open) return;
    if (mode === 'edit' && target) {
      form.setFieldsValue({
        name: target.name,
        parent_id: target.parent_id ?? undefined,
        description: target.description ?? '',
      });
    } else {
      form.resetFields();
      if (defaultParentId !== undefined) {
        form.setFieldsValue({ parent_id: defaultParentId });
      }
    }
  }, [open, mode, target, defaultParentId, form]);

  return (
    <Modal
      title={mode === 'edit' ? '编辑接口目录' : '新建接口目录'}
      open={open}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={loading}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" onFinish={onSubmit}>
        <Form.Item name="name" label="目录名称" rules={[{ required: true, message: '请输入目录名称' }]}>
          <Input placeholder="例如：交易核心域" />
        </Form.Item>
        <Form.Item name="parent_id" label="父级目录（可选）">
          <Select<number, ParentOption>
            showSearch
            allowClear
            placeholder="不选则为项目根目录"
            optionFilterProp="label"
            options={parentOptions}
            optionRender={(opt) => (
              <span style={{ paddingLeft: opt.data.depth * 14 }}>
                {opt.data.depth > 0 ? '└ ' : ''}
                {opt.data.name}
              </span>
            )}
          />
        </Form.Item>
        <Form.Item name="description" label="描述">
          <Input.TextArea rows={2} placeholder="可选：补充目录职责或所属业务域说明" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
