/**
 * 接口关联用例改绑目标接口弹窗：基于分页远程检索选择目标接口，并显式配置设为主绑定与是否移除原接口绑定。
 */
import { Form, Input, Modal, Space, Switch, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { apiTestingApi } from '@/domains/api-testing/api/apiTestingApi';
import { RemoteResourceSelect } from '@/shared/components/RemoteResourceSelect';

interface ApiRebindModalProps {
  projectId: number;
  open: boolean;
  currentApiId: number;
  caseCount: number;
  loading: boolean;
  onCancel: () => void;
  onSubmit: (payload: {
    target_api_definition_id: number;
    set_as_primary: boolean;
    remove_source_link: boolean;
    note: string;
  }) => void;
}

export function ApiRebindModal({
  projectId,
  open,
  currentApiId,
  caseCount,
  loading,
  onCancel,
  onSubmit,
}: ApiRebindModalProps) {
  const [targetApiId, setTargetApiId] = useState<number | undefined>(undefined);
  const [setAsPrimary, setSetAsPrimary] = useState(true);
  const [removeSourceLink, setRemoveSourceLink] = useState(true);
  const [note, setNote] = useState('');

  useEffect(() => {
    if (!open) {
      setTargetApiId(undefined);
      setSetAsPrimary(true);
      setRemoveSourceLink(true);
      setNote('');
    }
  }, [open]);

  return (
    <Modal
      title={`改绑关联接口（已选 ${caseCount} 条用例）`}
      open={open}
      onCancel={onCancel}
      confirmLoading={loading}
      okButtonProps={{ disabled: !targetApiId }}
      okText="确认改绑"
      onOk={() => {
        if (!targetApiId) return;
        onSubmit({
          target_api_definition_id: targetApiId,
          set_as_primary: setAsPrimary,
          remove_source_link: removeSourceLink,
          note: note.trim(),
        });
      }}
      destroyOnHidden
    >
      <Form layout="vertical">
        <Form.Item label="目标接口" required>
          <RemoteResourceSelect
            style={{ width: '100%' }}
            placeholder="搜索接口名称或路径"
            queryKeyPrefix={['project', projectId, 'rebind-api-picker', currentApiId]}
            fetchPage={async (params) => {
              const res = await apiTestingApi.listApis(projectId, params);
              const items = res.items
                .filter((a) => a.id !== currentApiId)
                .map((a) => ({ value: a.id, label: `${a.method} ${a.path} — ${a.name}` }));
              return { items, total: res.total };
            }}
            value={targetApiId}
            onChange={(val) => setTargetApiId(typeof val === 'number' ? val : Number(val))}
          />
        </Form.Item>
        <Form.Item>
          <Space direction="vertical" size={8}>
            <Space size={8}>
              <Switch size="small" checked={setAsPrimary} onChange={setSetAsPrimary} />
              <Typography.Text>同时设为用例主关联接口</Typography.Text>
            </Space>
            <Space size={8}>
              <Switch size="small" checked={removeSourceLink} onChange={setRemoveSourceLink} />
              <Typography.Text>移除与当前原接口的关联</Typography.Text>
            </Space>
          </Space>
        </Form.Item>
        <Form.Item label="变更备注（可选）">
          <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="例如：接口路径重构迁移" maxLength={120} />
        </Form.Item>
      </Form>
    </Modal>
  );
}
