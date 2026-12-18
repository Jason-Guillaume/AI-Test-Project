/**
 * 知识中心新建知识库与手工录入文档弹窗组件。
 */
import { Form, Input, Modal, Select } from 'antd';
import type { FormInstance } from 'antd';

export interface CreateKbValues {
  name: string;
  category?: string;
  description?: string;
}

export interface CreateDocValues {
  title: string;
  content: string;
  source_type?: string;
}

interface Props {
  createKbOpen: boolean;
  createDocOpen: boolean;
  kbLoading: boolean;
  docLoading: boolean;
  kbForm: FormInstance<CreateKbValues>;
  docForm: FormInstance<CreateDocValues>;
  onCloseKb: () => void;
  onCloseDoc: () => void;
  onSubmitKb: (values: CreateKbValues) => void;
  onSubmitDoc: (values: CreateDocValues) => void;
}

const KB_CATEGORY_OPTIONS = [
  { value: 'general', label: '通用知识' },
  { value: 'requirement', label: '需求规范' },
  { value: 'api_doc', label: '接口契约' },
  { value: 'business_doc', label: '业务规则' },
  { value: 'test_standard', label: '测试标准' },
  { value: 'defect', label: '缺陷复盘' },
];

export function KnowledgeCreateModals({
  createKbOpen,
  createDocOpen,
  kbLoading,
  docLoading,
  kbForm,
  docForm,
  onCloseKb,
  onCloseDoc,
  onSubmitKb,
  onSubmitDoc,
}: Props) {
  return (
    <>
      <Modal
        title="新建项目知识库"
        open={createKbOpen}
        onCancel={onCloseKb}
        onOk={() => kbForm.submit()}
        confirmLoading={kbLoading}
        destroyOnHidden
      >
        <Form form={kbForm} layout="vertical" onFinish={onSubmitKb}>
          <Form.Item name="name" label="知识库名称" rules={[{ required: true, message: '请输入知识库名称' }]}>
            <Input placeholder="例如：订单规则与支付风控规范" />
          </Form.Item>
          <Form.Item name="category" label="业务分类" initialValue="general">
            <Select options={KB_CATEGORY_OPTIONS} />
          </Form.Item>
          <Form.Item name="description" label="描述">
            <Input.TextArea rows={3} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title="录入知识文档"
        open={createDocOpen}
        width={640}
        onCancel={onCloseDoc}
        onOk={() => docForm.submit()}
        confirmLoading={docLoading}
        destroyOnHidden
      >
        <Form form={docForm} layout="vertical" onFinish={onSubmitDoc}>
          <Form.Item name="title" label="文档标题" rules={[{ required: true, message: '请输入文档标题' }]}>
            <Input placeholder="例如：订单状态机与逆向退款业务规范" />
          </Form.Item>
          <Form.Item name="content" label="正文内容（支持 Markdown）" rules={[{ required: true, message: '请输入正文内容' }]}>
            <Input.TextArea rows={8} placeholder="粘贴需求文档、接口规范或测试策略..." />
          </Form.Item>
        </Form>
      </Modal>
    </>
  );
}
