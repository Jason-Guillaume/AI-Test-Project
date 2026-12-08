/**
 * 数据工厂规则配置与实时生成预览标签页组件。
 */
import { DownloadOutlined, PlayCircleOutlined } from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import { App, Button, Form, InputNumber, Select, Space } from 'antd';
import { useState } from 'react';
import { dataFactoryApi } from '../api/dataFactoryApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { downloadBlob } from '@/shared/lib/fileDownload';
import { safeJsonStringify } from '@/shared/lib/formatters';

export function DataRulePreviewTab({ projectId }: { projectId: number }) {
  const { message } = App.useApp();
  const [toolName, setToolName] = useState<'faker_batch' | 'polyfactory_batch'>('faker_batch');
  const [count, setCount] = useState(3);
  const [seed, setSeed] = useState<number>();
  const [fields, setFields] = useState(['name', 'phone', 'email']);
  const [previewText, setPreviewText] = useState('');

  const invokeMutation = useMutation({
    mutationFn: () =>
      dataFactoryApi.invoke(projectId, toolName, {
        count,
        seed,
        ...(toolName === 'faker_batch' ? { fields: Object.fromEntries(fields.map((f) => [f, f])) } : {}),
      }),
    onSuccess: (res) => {
      setPreviewText(safeJsonStringify(res));
      message.success('生成预览成功');
    },
    onError: (e) => message.error(getErrorMessage(e, '生成失败')),
  });

  return (
    <div className="atp-split-pane" style={{ gridTemplateColumns: '1fr 1fr' }}>
      <Space direction="vertical" className="atp-full-width" size={10}>
        <Space wrap>
          <Select
            value={toolName}
            onChange={setToolName}
            style={{ width: 220 }}
            options={[
              { value: 'faker_batch', label: '用户与身份数据' },
              { value: 'polyfactory_batch', label: '订单数据' },
            ]}
          />
          <Button
            type="primary"
            icon={<PlayCircleOutlined />}
            loading={invokeMutation.isPending}
            disabled={toolName === 'faker_batch' && !fields.length}
            onClick={() => invokeMutation.mutate()}
          >
            生成预览
          </Button>
          <Button
            icon={<DownloadOutlined />}
            disabled={!previewText}
            onClick={() => previewText && downloadBlob(new Blob([previewText], { type: 'application/json' }), `data-factory-${toolName}.json`)}
          >
            导出 JSON
          </Button>
        </Space>
        <Form layout="vertical">
          {toolName === 'faker_batch' ? (
            <Form.Item label="生成字段">
              <Select
                aria-label="生成字段"
                mode="multiple"
                value={fields}
                onChange={setFields}
                options={Object.entries({ name: '姓名', phone: '手机号', email: '邮箱', id_card: '证件号', uuid: '唯一标识' }).map(([value, label]) => ({ value, label }))}
              />
            </Form.Item>
          ) : null}
          <Form.Item label="生成数量">
            <InputNumber aria-label="生成数量" min={1} max={100} precision={0} value={count} onChange={(v) => setCount(v ?? 1)} />
          </Form.Item>
          <Form.Item label="随机种子">
            <InputNumber aria-label="随机种子" precision={0} value={seed} onChange={(v) => setSeed(v ?? undefined)} />
          </Form.Item>
        </Form>
      </Space>
      <CodeEditor title="生成预览结果" language="json" readOnly height={260} value={previewText || '// 点击左侧「生成预览」查看实时生成的测试数据'} />
    </div>
  );
}
