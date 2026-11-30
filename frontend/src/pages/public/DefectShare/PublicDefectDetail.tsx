// 公开缺陷详情面板，供单条分享入口和批次分享右侧/手机详情页共用。
// 负责按阅读顺序展示授权字段（问题正文优先于补充信息、接口信息、附件与测试证据），
// 校验异步响应归属防止快速切换时慢响应覆盖当前条目，并支持按 shareId 隔离的修复草稿。
// 不使用任何持久化存储或控制台日志，凭证仅由父组件从内存传入。
import { ArrowLeftOutlined, CheckCircleOutlined, LeftOutlined, RightOutlined } from '@ant-design/icons';
import { App, Button, Collapse, Input, Spin, Tag, Typography } from 'antd';
import { isAxiosError } from 'axios';
import { useEffect, useMemo, useRef, useState } from 'react';
import { publicDefectApi, type PublicDefect } from '@/features/defects/api/publicShare';
import { forgetShareToken } from '@/features/defects/api/shareToken';
import { getErrorMessage } from '@/shared/api/client';
import {
  EMPTY_REPAIR_DRAFT,
  isRepairDraftDirty,
  summarizeBlockText,
  type RepairDraft,
} from './batchState';
import { PublicAttachmentItem } from './PublicAttachmentItem';

const STATUS_COLOR: Record<string, string> = {
  待确认: 'orange',
  处理中: 'blue',
  已修复: 'cyan',
  已关闭: 'default',
  已拒绝: 'red',
};

/** 手机端批次详情页顶部导航配置。 */
export interface MobileDetailNav {
  index: number;
  total: number;
  prevShareId: string | null;
  nextShareId: string | null;
  onBack: () => void;
  onSelect: (shareId: string) => void;
}

interface PublicDefectDetailProps {
  shareId: string;
  batchId?: string;
  token: string;
  tokenKey: string;
  draft?: RepairDraft;
  onDraftChange?: (shareId: string, next: RepairDraft | null) => void;
  onStatusChange?: (shareId: string, liveStatus: string) => void;
  mobileNav?: MobileDetailNav;
}

/** 把公开接口错误转换为不含敏感信息的中文提示。 */
function friendlyError(error: unknown): string {
  if (!isAxiosError(error)) return '网络异常，请稍后重试';
  return getErrorMessage(error, '分享链接暂时无法打开');
}

/** 判断响应是否意味着凭证无效、过期或被撤销。 */
function isTokenRejected(error: unknown): boolean {
  if (!isAxiosError(error) || !error.response) return false;
  return [401, 403, 404, 410].includes(error.response.status);
}

/** 判断错误是否来自切换条目或卸载时的主动取消。 */
function isCanceledError(error: unknown): boolean {
  return isAxiosError(error) && error.code === 'ERR_CANCELED';
}

/** 将授权字段值格式化为可读文本。 */
function textOf(value: unknown): string {
  if (value == null || value === '') return '未记录';
  if (typeof value === 'string') return value;
  return JSON.stringify(value, null, 2);
}

/**
 * 公开缺陷详情组件。
 *
 * 会发请求：
 *   - shareId 变化时请求 publicDefectApi.batchItem 或 publicDefectApi.get；
 *   - 详情读取成功后调用 recordBatchView / recordView；
 *   - 用户确认提交修复后调用 resolveBatchItem / resolve，再拉取最新详情同步状态。
 * 并发保护：通过 AbortController 与递增请求序号校验归属，防止慢响应覆盖新选中条目。
 */
export function PublicDefectDetail({
  shareId,
  batchId,
  token,
  tokenKey,
  draft,
  onDraftChange,
  onStatusChange,
  mobileNav,
}: PublicDefectDetailProps) {
  const { message, modal } = App.useApp();
  const [data, setData] = useState<PublicDefect | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);

  // 单条分享独立持有草稿；批次分享由父组件按 shareId 隔离暂存，避免切换丢失或串条。
  const [localDraft, setLocalDraft] = useState<RepairDraft>(EMPTY_REPAIR_DRAFT);
  const activeDraft = onDraftChange ? (draft ?? EMPTY_REPAIR_DRAFT) : localDraft;
  const hasSavedDraft = isRepairDraftDirty(activeDraft);

  // 有未提交草稿时自动展开修复表单，提醒用户此前内容已保留。
  const [repairOpen, setRepairOpen] = useState(() => hasSavedDraft);

  const requestSeqRef = useRef(0);
  const activeShareIdRef = useRef(shareId);
  const repairInputRef = useRef<HTMLTextAreaElement | null>(null);
  const onStatusChangeRef = useRef(onStatusChange);
  onStatusChangeRef.current = onStatusChange;

  useEffect(() => {
    activeShareIdRef.current = shareId;
  }, [shareId]);

  useEffect(() => {
    // 切换条目后按该条目的草稿状态重置表单展开态，避免旧条目状态残留。
    setRepairOpen(isRepairDraftDirty(onDraftChange ? draft : EMPTY_REPAIR_DRAFT));
    if (!onDraftChange) {
      setLocalDraft(EMPTY_REPAIR_DRAFT);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shareId]);

  useEffect(() => {
    if (!shareId || !token) {
      setData(null);
      setLoading(false);
      setError('未检测到访问凭证，请重新使用飞书分享链接进入；为保障安全，页面刷新不会保留凭证。');
      return;
    }

    // 切换条目时立即清空旧详情与旧错误，保证慢响应期间绝不展示上一条内容。
    setData(null);
    setError(null);
    setLoading(true);

    const controller = new AbortController();
    const seq = ++requestSeqRef.current;
    const requestedShareId = shareId;

    const loader = batchId
      ? publicDefectApi.batchItem(batchId, requestedShareId, token, controller.signal)
      : publicDefectApi.get(requestedShareId, token, controller.signal);

    loader
      .then((detail) => {
        // 响应归属校验：若用户已切换到其他条目或组件卸载，丢弃迟到响应且不写入访问记录。
        if (controller.signal.aborted || requestSeqRef.current !== seq || activeShareIdRef.current !== requestedShareId) {
          return;
        }
        setData(detail);
        document.title = detail.content.title
          ? `${detail.content.bug_no || '缺陷'} ${detail.content.title}`
          : '缺陷详情';
        onStatusChangeRef.current?.(requestedShareId, detail.live_status);
        const viewRecorder = batchId
          ? publicDefectApi.recordBatchView(batchId, requestedShareId, token)
          : publicDefectApi.recordView(requestedShareId, token);
        viewRecorder.catch(() => undefined);
      })
      .catch((reason) => {
        if (controller.signal.aborted || isCanceledError(reason) || requestSeqRef.current !== seq) {
          return;
        }
        if (isTokenRejected(reason)) {
          forgetShareToken(tokenKey);
        }
        setError(friendlyError(reason));
      })
      .finally(() => {
        if (!controller.signal.aborted && requestSeqRef.current === seq) {
          setLoading(false);
        }
      });

    return () => {
      controller.abort();
    };
  }, [shareId, batchId, token, tokenKey]);

  /** 更新当前条目的修复草稿；全部清空时通知父级移除草稿标记。 */
  function updateDraft(patch: Partial<RepairDraft>) {
    const next: RepairDraft = { ...activeDraft, ...patch };
    if (onDraftChange) {
      onDraftChange(shareId, isRepairDraftDirty(next) ? next : null);
    } else {
      setLocalDraft(next);
    }
  }

  /** 展开或收起修复表单；展开时聚焦修复说明输入框。 */
  function handleToggleRepairForm() {
    setRepairOpen((open) => {
      const next = !open;
      if (next) {
        window.requestAnimationFrame(() => repairInputRef.current?.focus());
      }
      return next;
    });
  }

  /** 二次确认后提交已解决，并用服务端最新状态同步当前详情与批次清单。 */
  function submit() {
    if (!data?.can_submit || !token) return;
    const repair = activeDraft.description.trim();
    if (!repair) {
      message.warning('请填写修复说明');
      return;
    }
    const targetShareId = shareId;
    modal.confirm({
      title: '确认提交已解决？',
      content: '是否确认该缺陷已经修复，并提交修复结果？',
      okText: '确认已解决',
      cancelText: '取消',
      onOk: async () => {
        setSubmitting(true);
        try {
          const body = {
            repair_description: repair,
            fix_version: activeDraft.version.trim() || undefined,
            commit_sha: activeDraft.commitSha.trim() || undefined,
            reporter_name: activeDraft.name.trim() || undefined,
          };
          const result = batchId
            ? await publicDefectApi.resolveBatchItem(batchId, targetShareId, token, body)
            : await publicDefectApi.resolve(targetShareId, token, body);
          const latest = batchId
            ? await publicDefectApi.batchItem(batchId, targetShareId, token)
            : await publicDefectApi.get(targetShareId, token);

          // 清除已提交条目的草稿并同步批次清单状态。
          if (onDraftChange) {
            onDraftChange(targetShareId, null);
          } else {
            setLocalDraft(EMPTY_REPAIR_DRAFT);
          }
          onStatusChangeRef.current?.(targetShareId, latest.live_status);

          // 仅当仍在查看同一条目时刷新当前详情面板，防止串入其他条目。
          if (activeShareIdRef.current === targetShareId) {
            setData(latest);
            setRepairOpen(false);
          }
          message.success(result.message);
        } catch (reason) {
          if (isTokenRejected(reason)) {
            forgetShareToken(tokenKey);
          }
          message.error(friendlyError(reason));
        } finally {
          setSubmitting(false);
        }
      },
    });
  }

  const content = data?.content;

  // 问题正文优先展示，按缺陷描述 → 实际结果 → 预期结果 → 复现步骤排列。
  const problemFields = useMemo(() => {
    if (!content) return [];
    return ([
      ['缺陷描述', content.description],
      ['实际结果', content.actual_result],
      ['预期结果', content.expected_result],
      ['复现步骤', content.steps_to_reproduce],
    ] as Array<[string, unknown]>).filter(([, value]) => value !== undefined);
  }, [content]);

  // 补充信息仅展示已授权字段；空面板自动省略。
  const metaFields = useMemo(() => {
    if (!content) return [];
    return ([
      ['所属项目', content.project_name],
      ['发现环境', content.environment],
      ['创建人', content.reporter_name],
    ] as Array<[string, unknown]>).filter(([, value]) => value !== undefined);
  }, [content]);

  // 接口信息：短字段直接展示，请求头/请求体/响应默认折叠。
  const hasApiSection = useMemo(() => {
    if (!content) return false;
    return (['api_method', 'api_url', 'api_request_headers', 'api_request_body', 'api_response'] as const)
      .some((field) => content[field] !== undefined);
  }, [content]);

  const apiCollapseItems = useMemo(() => {
    if (!content) return [];
    const specs: Array<[string, string, unknown]> = [
      ['headers', '请求头', content.api_request_headers],
      ['body', '请求体', content.api_request_body],
      ['response', '接口响应', content.api_response],
    ];
    return specs
      .filter(([, , value]) => value !== undefined)
      .map(([key, label, value]) => {
        const formatted = textOf(value);
        return {
          key,
          label: (
            <span className="public-defect-collapse-label">
              <span>{label}</span>
              <Typography.Text type="secondary" className="public-defect-collapse-summary">
                {summarizeBlockText(formatted)}
              </Typography.Text>
            </span>
          ),
          children: <pre className="public-defect-log">{formatted}</pre>,
        };
      });
  }, [content]);

  // 测试证据：先展示摘要计数，原始 JSON 默认收起。
  const evidenceSummary = useMemo(() => {
    if (!content) return null;
    const parts: string[] = [];
    if (content.sources !== undefined) parts.push(`来源关联 ${content.sources.length} 条`);
    if (content.agent_executions !== undefined) parts.push(`智能体执行 ${content.agent_executions.length} 条`);
    if (content.allure !== undefined) parts.push(content.allure ? '包含 Allure 报告' : '无 Allure 链接');
    if (parts.length === 0) return null;
    const raw = textOf({
      ...(content.sources !== undefined ? { sources: content.sources } : {}),
      ...(content.agent_executions !== undefined ? { agent_executions: content.agent_executions } : {}),
      ...(content.allure !== undefined ? { allure: content.allure } : {}),
    });
    return { summaryText: parts.join(' · '), raw };
  }, [content]);

  return (
    <div className="public-defect-detail-shell">
      {mobileNav && (
        <nav className="public-defect-mobile-bar" aria-label="缺陷浏览导航">
          <Button
            icon={<ArrowLeftOutlined />}
            onClick={mobileNav.onBack}
          >
            返回清单
          </Button>
          <Typography.Text type="secondary" className="public-defect-mobile-counter">
            {mobileNav.index >= 0 ? `第 ${mobileNav.index + 1} / ${mobileNav.total} 条` : `共 ${mobileNav.total} 条`}
          </Typography.Text>
          <div className="public-defect-mobile-step">
            <Button
              size="small"
              icon={<LeftOutlined />}
              disabled={!mobileNav.prevShareId}
              onClick={() => mobileNav.prevShareId && mobileNav.onSelect(mobileNav.prevShareId)}
              aria-label="上一条"
            >
              上一条
            </Button>
            <Button
              size="small"
              icon={<RightOutlined />}
              iconPosition="end"
              disabled={!mobileNav.nextShareId}
              onClick={() => mobileNav.nextShareId && mobileNav.onSelect(mobileNav.nextShareId)}
              aria-label="下一条"
            >
              下一条
            </Button>
          </div>
        </nav>
      )}

      <header className="public-defect-card public-defect-detail-header">
        <div className="public-defect-header-top">
          <Typography.Text type="secondary" className="public-defect-eyebrow">
            {batchId ? '批次缺陷详情' : '测试开发平台 · 免登录缺陷详情'}
          </Typography.Text>
          {data?.can_submit && (
            <Button
              type={repairOpen ? 'default' : 'primary'}
              icon={<CheckCircleOutlined />}
              onClick={handleToggleRepairForm}
            >
              {repairOpen ? '收起修复表单' : hasSavedDraft ? '继续提交修复' : '提交修复'}
            </Button>
          )}
        </div>

        {loading && (
          <div className="public-defect-loading-row">
            <Spin size="small" />
            <Typography.Text type="secondary">正在读取缺陷详情...</Typography.Text>
          </div>
        )}

        {!loading && error && (
          <div className="public-defect-error-block" role="alert">
            <Typography.Title level={3} className="public-defect-title">
              无法打开分享链接
            </Typography.Title>
            <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
              {error}
            </Typography.Paragraph>
          </div>
        )}

        {!loading && data && content && (
          <>
            <Typography.Title level={3} className="public-defect-title">
              {content.bug_no || '缺陷'} {content.title || ''}
            </Typography.Title>
            <div className="public-defect-meta">
              <Tag color={STATUS_COLOR[data.live_status] || 'blue'}>当前状态：{data.live_status}</Tag>
              {content.severity_label && <Tag color="red">{content.severity_label}</Tag>}
              {content.created_at && <Tag>创建于 {content.created_at}</Tag>}
              {hasSavedDraft && data.can_submit && <Tag color="gold">有未提交草稿</Tag>}
            </div>
          </>
        )}
      </header>

      {!loading && data && content && (
        <>
          {data.can_submit && repairOpen && (
            <section className="public-defect-panel public-defect-repair-panel" aria-label="提交修复结果">
              <div className="public-defect-panel-head">
                <Typography.Title level={4} className="public-defect-section-title">
                  提交修复结果
                </Typography.Title>
                {hasSavedDraft && (
                  <Typography.Text type="secondary" className="public-defect-caption">
                    内容仅暂存在当前页面内存，切换条目不会串入其他缺陷
                  </Typography.Text>
                )}
              </div>
              <Typography.Paragraph type="secondary" className="public-defect-caption">
                {data.identity_note} 当前操作来自免登录分享链接。
              </Typography.Paragraph>
              <Input.TextArea
                ref={(instance) => {
                  repairInputRef.current = instance?.resizableTextArea?.textArea ?? null;
                }}
                value={activeDraft.description}
                onChange={(event) => updateDraft({ description: event.target.value })}
                rows={4}
                maxLength={2000}
                placeholder="请填写修复说明"
              />
              <div className="public-defect-repair-grid">
                <Input
                  value={activeDraft.version}
                  onChange={(event) => updateDraft({ version: event.target.value })}
                  maxLength={80}
                  placeholder="修复版本（选填）"
                />
                <Input
                  value={activeDraft.commitSha}
                  onChange={(event) => updateDraft({ commitSha: event.target.value })}
                  maxLength={64}
                  placeholder="Commit SHA（选填）"
                />
                <Input
                  value={activeDraft.name}
                  onChange={(event) => updateDraft({ name: event.target.value })}
                  maxLength={40}
                  placeholder="你的姓名（选填，自报且未认证）"
                />
              </div>
              <div className="public-defect-actions">
                <Button type="primary" loading={submitting} onClick={submit}>
                  已解决
                </Button>
                <Button onClick={() => setRepairOpen(false)}>收起</Button>
              </div>
            </section>
          )}

          {problemFields.length > 0 && (
            <section className="public-defect-panel">
              <Typography.Title level={4} className="public-defect-section-title">
                问题详情
              </Typography.Title>
              <div className="public-defect-reading-stack">
                {problemFields.map(([label, value]) => (
                  <div key={label} className="public-defect-field-block">
                    <Typography.Text strong className="public-defect-field-label">
                      {label}
                    </Typography.Text>
                    <Typography.Paragraph className="public-defect-body-text">
                      {textOf(value)}
                    </Typography.Paragraph>
                  </div>
                ))}
              </div>
            </section>
          )}

          {metaFields.length > 0 && (
            <section className="public-defect-panel">
              <Typography.Title level={4} className="public-defect-section-title">
                基本信息
              </Typography.Title>
              <div className="public-defect-grid">
                {metaFields.map(([label, value]) => (
                  <div key={label} className="public-defect-grid-row">
                    <Typography.Text type="secondary">{label}</Typography.Text>
                    <Typography.Text className="public-defect-wrap-text">{textOf(value)}</Typography.Text>
                  </div>
                ))}
              </div>
            </section>
          )}

          {hasApiSection && (
            <section className="public-defect-panel">
              <Typography.Title level={4} className="public-defect-section-title">
                接口信息
              </Typography.Title>
              {(content.api_method || content.api_url !== undefined) && (
                <div className="public-defect-api-summary">
                  {content.api_method && <Tag color="geekblue">{content.api_method}</Tag>}
                  {content.api_url !== undefined && (
                    <Typography.Text className="public-defect-wrap-text">
                      {textOf(content.api_url)}
                    </Typography.Text>
                  )}
                </div>
              )}
              {apiCollapseItems.length > 0 && (
                <Collapse
                  size="small"
                  className="public-defect-collapse"
                  defaultActiveKey={[]}
                  items={apiCollapseItems}
                />
              )}
            </section>
          )}

          {content.attachments !== undefined && (
            <section className="public-defect-panel">
              <Typography.Title level={4} className="public-defect-section-title">
                附件{content.attachments.length > 0 ? `（${content.attachments.length}）` : ''}
              </Typography.Title>
              {content.attachments.length > 0 ? (
                <div className="public-defect-attachment-list">
                  {content.attachments.map((attachment) => (
                    <PublicAttachmentItem
                      key={`${shareId}-${attachment.id}`}
                      shareId={shareId}
                      batchId={batchId}
                      token={token}
                      attachment={attachment}
                    />
                  ))}
                </div>
              ) : (
                <Typography.Text type="secondary">本次分享时没有附件</Typography.Text>
              )}
            </section>
          )}

          {evidenceSummary && (
            <section className="public-defect-panel">
              <Typography.Title level={4} className="public-defect-section-title">
                测试证据
              </Typography.Title>
              <Typography.Paragraph type="secondary" className="public-defect-caption">
                {evidenceSummary.summaryText}
              </Typography.Paragraph>
              <Collapse
                size="small"
                className="public-defect-collapse"
                defaultActiveKey={[]}
                items={[
                  {
                    key: 'raw-evidence',
                    label: (
                      <span className="public-defect-collapse-label">
                        <span>查看原始证据内容</span>
                        <Typography.Text type="secondary" className="public-defect-collapse-summary">
                          {summarizeBlockText(evidenceSummary.raw)}
                        </Typography.Text>
                      </span>
                    ),
                    children: <pre className="public-defect-log">{evidenceSummary.raw}</pre>,
                  },
                ]}
              />
            </section>
          )}

          <section className="public-defect-panel">
            <Typography.Title level={4} className="public-defect-section-title">
              开发处理
            </Typography.Title>
            <Typography.Paragraph type="secondary" className="public-defect-caption">
              {data.identity_note} 当前操作来自免登录分享链接。
            </Typography.Paragraph>
            <Typography.Paragraph className="public-defect-status-line">
              当前状态：{data.live_status}
            </Typography.Paragraph>
            {data.resolution && (
              <div className="public-defect-resolution-box">
                <Typography.Paragraph className="public-defect-body-text">
                  已提交修复结果：{data.resolution.repair_description}
                </Typography.Paragraph>
                <Typography.Text type="secondary" className="public-defect-caption">
                  提交时间：{new Date(data.resolution.submitted_at).toLocaleString()}
                  {data.resolution.fix_version ? ` · 修复版本：${data.resolution.fix_version}` : ''}
                  {data.resolution.commit_sha ? ` · Commit：${data.resolution.commit_sha}` : ''}
                  {data.resolution.actor_display_name ? ` · 自报姓名：${data.resolution.actor_display_name}` : ''}
                </Typography.Text>
              </div>
            )}
            {data.can_submit && !repairOpen && (
              <Button type="primary" onClick={handleToggleRepairForm}>
                {hasSavedDraft ? '继续填写修复说明' : '提交修复'}
              </Button>
            )}
            {!data.can_submit && (
              <Typography.Text type="secondary">
                {data.allow_resolve ? '当前状态不能再次提交修复。' : '该链接不允许提交修复结果。'}
              </Typography.Text>
            )}
          </section>
        </>
      )}
    </div>
  );
}
