/**
 * 用例侧主/辅接口关联双向管理条：支持查看当前主绑定与辅助接口、跳转接口调试台、改绑/设为主接口与解绑。
 */
import { DeleteOutlined, LinkOutlined, SwapOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Checkbox, Popconfirm, Space, Spin, Switch, Tag, Typography } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiTestingApi } from '@/domains/api-testing/api/apiTestingApi';
import { apiMatchingApi } from '@/domains/test-management/api/apiMatchingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { RemoteResourceSelect } from '@/shared/components/RemoteResourceSelect';
import { MethodTag } from '@/shared/components/StatusTag';

interface CaseApiLinksBarProps {
  projectId: number;
  caseId: number;
}

export function CaseApiLinksBar({ projectId, caseId }: CaseApiLinksBarProps) {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [targetApiId, setTargetApiId] = useState<number | undefined>(undefined);
  const [makePrimary, setMakePrimary] = useState(true);
  const [removePrevPrimary, setRemovePrevPrimary] = useState(false);
  const [setCaseTypeApi, setSetCaseTypeApi] = useState(false);

  const apiLinksQuery = useQuery({
    queryKey: ['project', projectId, 'case-api-links', caseId],
    queryFn: () => apiMatchingApi.getCaseApiLinks(projectId, caseId),
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'case-api-links', caseId] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'execution-links', caseId] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'api-linked-cases'] });
  };

  const rebindMutation = useMutation({
    mutationFn: (payload: { apiId: number; make_primary: boolean; remove_previous_primary_link: boolean }) =>
      apiMatchingApi.rebindCaseApi(projectId, caseId, {
        api_definition_id: payload.apiId,
        make_primary: payload.make_primary,
        remove_previous_primary_link: payload.remove_previous_primary_link,
        set_case_type_api: setCaseTypeApi,
        note: '',
      }),
    onSuccess: () => {
      message.success('接口关联已更新');
      setTargetApiId(undefined);
      invalidate();
    },
    onError: (e) => message.error(getErrorMessage(e, '接口关联更新失败')),
  });

  const unbindMutation = useMutation({
    mutationFn: (apiId: number) => apiMatchingApi.unbindCaseApi(projectId, caseId, apiId),
    onSuccess: () => {
      message.success('已解除接口关联');
      invalidate();
    },
    onError: (e) => message.error(getErrorMessage(e, '解除接口关联失败')),
  });

  const links = apiLinksQuery.data?.links ?? [];

  return (
    <Card size="small" title={<Space size={6}><LinkOutlined /><span>接口双向关联（主/辅绑定）</span></Space>}>
      <Space direction="vertical" size={10} style={{ width: '100%' }}>
        {apiLinksQuery.isLoading ? (
          <Spin size="small" />
        ) : links.length === 0 ? (
          <Typography.Text type="secondary">当前用例尚未关联任何接口定义，可在下方选择接口绑定。</Typography.Text>
        ) : (
          <Space direction="vertical" size={6} style={{ width: '100%' }}>
            {links.map((lk) => (
              <div
                key={`${lk.api_definition_id}-${lk.link_id ?? 'primary'}`}
                style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}
              >
                <Space size={6} wrap>
                  <Tag color={lk.is_primary ? 'blue' : 'default'}>{lk.is_primary ? '主接口' : '辅助接口'}</Tag>
                  <MethodTag method={lk.method} />
                  <Typography.Link onClick={() => navigate(`/workspace/api-testing?apiId=${lk.api_definition_id}`)}>
                    {lk.path}
                  </Typography.Link>
                  {lk.name ? <Typography.Text type="secondary">{lk.name}</Typography.Text> : null}
                </Space>
                <Space size={4}>
                  {!lk.is_primary && (
                    <Button
                      size="small" type="link" icon={<SwapOutlined />}
                      loading={rebindMutation.isPending}
                      onClick={() =>
                        rebindMutation.mutate({
                          apiId: lk.api_definition_id,
                          make_primary: true,
                          remove_previous_primary_link: false,
                        })
                      }
                    >
                      设为主接口
                    </Button>
                  )}
                  <Popconfirm
                    title={lk.is_primary ? '确认解除主接口关联？若有其他辅助接口将自动顺位补齐。' : '确认解除该辅助接口关联？'}
                    onConfirm={() => unbindMutation.mutate(lk.api_definition_id)}
                  >
                    <Button size="small" type="link" danger icon={<DeleteOutlined />} loading={unbindMutation.isPending}>
                      解绑
                    </Button>
                  </Popconfirm>
                </Space>
              </div>
            ))}
          </Space>
        )}

        <Space wrap size={8}>
          <RemoteResourceSelect
            size="small"
            style={{ width: 280 }}
            placeholder="搜索并选择要绑定或改绑的接口"
            queryKeyPrefix={['project', projectId, 'case-api-picker']}
            fetchPage={async (params) => {
              const res = await apiTestingApi.listApis(projectId, params);
              return { items: res.items.map((a) => ({ value: a.id, label: `${a.method} ${a.path} — ${a.name}` })), total: res.total };
            }}
            value={targetApiId}
            onChange={(val) => setTargetApiId(typeof val === 'number' ? val : Number(val))}
          />
          <Space size={4}>
            <Switch size="small" checked={makePrimary} onChange={setMakePrimary} />
            <Typography.Text style={{ fontSize: 12 }}>设为主接口</Typography.Text>
          </Space>
          {makePrimary && (
            <Checkbox checked={removePrevPrimary} onChange={(e) => setRemovePrevPrimary(e.target.checked)}>
              <span style={{ fontSize: 12 }}>同时解绑旧主接口</span>
            </Checkbox>
          )}
          <Checkbox checked={setCaseTypeApi} onChange={(e) => setSetCaseTypeApi(e.target.checked)}>
            <span style={{ fontSize: 12 }}>同步设为 api 类型</span>
          </Checkbox>
          <Button
            size="small"
            type="primary"
            disabled={!targetApiId}
            loading={rebindMutation.isPending}
            onClick={() => {
              if (!targetApiId) return;
              rebindMutation.mutate({
                apiId: targetApiId,
                make_primary: makePrimary,
                remove_previous_primary_link: removePrevPrimary,
              });
            }}
          >
            绑定 / 改绑
          </Button>
        </Space>
      </Space>
    </Card>
  );
}
