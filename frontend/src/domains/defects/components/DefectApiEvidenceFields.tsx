/**
 * 接口缺陷专属证据字段区块：在缺陷归类为「接口」时动态展开，采集请求方法、地址、头、请求体与响应。
 */
import { Col, Form, Input, Row, Select, Typography } from 'antd';
import { API_METHOD_OPTIONS } from '@/domains/defects/constants/defectOptions';

export function DefectApiEvidenceFields() {
  return (
    <div
      style={{
        padding: 12,
        marginBottom: 16,
        borderRadius: 6,
        border: '1px solid var(--ant-color-border-secondary, #e8e8e8)',
        background: 'var(--ant-color-fill-quaternary, #fafafa)',
      }}
    >
      <Typography.Text strong style={{ display: 'block', marginBottom: 10 }}>
        接口请求与响应证据
      </Typography.Text>
      <Row gutter={12}>
        <Col xs={24} sm={7}>
          <Form.Item name="api_method" label="请求方法">
            <Select allowClear placeholder="GET / POST" options={API_METHOD_OPTIONS} />
          </Form.Item>
        </Col>
        <Col xs={24} sm={17}>
          <Form.Item name="api_url" label="请求地址">
            <Input placeholder="/api/v1/orders 或完整 URL（请勿包含明文密钥）" />
          </Form.Item>
        </Col>
      </Row>
      <Form.Item name="api_request_headers" label="请求头（脱敏）">
        <Input.TextArea rows={2} placeholder="例如：Content-Type: application/json" />
      </Form.Item>
      <Form.Item name="api_request_body" label="请求体">
        <Input.TextArea rows={3} placeholder="粘贴 JSON 或表单参数" />
      </Form.Item>
      <Form.Item
        name="api_response"
        label="异常响应报文"
        tooltip="请先脱敏 Token、密码、手机号等敏感信息后再提交"
        style={{ marginBottom: 0 }}
      >
        <Input.TextArea rows={3} placeholder="粘贴接口返回的错误码或异常响应体" />
      </Form.Item>
    </div>
  );
}
