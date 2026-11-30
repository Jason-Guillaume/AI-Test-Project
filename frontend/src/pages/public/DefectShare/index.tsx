// 免登录缺陷公开分享入口页。
// 本页不使用控制台布局，也不读取平台登录态；凭证只从 URL Fragment 读取并保存在内存中。
// 职责：
//   - 单条分享（/public/defects/share/:shareId）：直接展示 PublicDefectDetail；
//   - 批次分享（/public/defects/share/batch/:batchId）：
//     * 桌面端（> 720px）采用左侧清单、右侧详情双栏布局，默认选中首条；
//     * 手机端（<= 720px）首屏先展示可搜索、筛选、分页的清单，不预加载详情和访问记录，
//       点选后进入全宽详情，返回时恢复搜索词、筛选、页码、滚动位置与焦点。
// 已知限制：当前批次搜索与分页基于单次返回的摘要在前端执行，后端分页待大批次实测决定。
import { SearchOutlined } from '@ant-design/icons';
import { Button, Empty, Input, Pagination, Select, Spin, Tag, Typography } from 'antd';
import { isAxiosError } from 'axios';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import { publicDefectApi, type PublicBatch } from '@/features/defects/api/publicShare';
import { captureShareToken, forgetShareToken } from '@/features/defects/api/shareToken';
import { getErrorMessage } from '@/shared/api/client';
import {
  BATCH_PAGE_SIZE,
  extractSeverityOptions,
  filterBatchItems,
  getAdjacentShareIds,
  pageForShareId,
  paginateBatchItems,
  type RepairDraft,
} from './batchState';
import { PublicDefectDetail } from './PublicDefectDetail';
import './share.css';

const MOBILE_MEDIA_QUERY = '(max-width: 720px)';

const STATUS_COLOR: Record<string, string> = {
  待确认: 'orange',
  处理中: 'blue',
  已修复: 'cyan',
  已关闭: 'default',
  已拒绝: 'red',
};

interface MobileReturnSnapshot {
  scrollY: number;
  originShareId: string;
  originPage: number;
}

interface PendingListRestore {
  shareId: string;
  scrollY: number | null;
}

/** 将公开接口错误转为安全提示文案，不泄露凭证或内部实现。 */
function friendlyError(error: unknown): string {
  if (!isAxiosError(error)) return '网络异常，请稍后重试';
  return getErrorMessage(error, '分享链接暂时无法打开');
}

/** 判定是否为凭证无效、过期或已撤销的状态码。 */
function isTokenRejected(error: unknown): boolean {
  if (!isAxiosError(error) || !error.response) return false;
  return [401, 403, 404, 410].includes(error.response.status);
}

/** 判定是否为组件卸载或重拉触发的主动取消错误。 */
function isCanceledError(error: unknown): boolean {
  return isAxiosError(error) && error.code === 'ERR_CANCELED';
}

/** 监听窄屏断点（720px），驱动批次页在桌面双栏与手机清单/详情两步流之间切换。 */
function useIsMobileViewport(): boolean {
  const [isMobile, setIsMobile] = useState(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
    return window.matchMedia(MOBILE_MEDIA_QUERY).matches;
  });

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mediaQuery = window.matchMedia(MOBILE_MEDIA_QUERY);
    const handleChange = (event: MediaQueryListEvent) => setIsMobile(event.matches);
    setIsMobile(mediaQuery.matches);
    mediaQuery.addEventListener('change', handleChange);
    return () => mediaQuery.removeEventListener('change', handleChange);
  }, []);

  return isMobile;
}

/**
 * 公开缺陷分享路由入口。按 batchId / shareId 隔离视图并注入防索引、防 Referer 元信息。
 */
export function PublicDefectSharePage() {
  const { shareId = '', batchId } = useParams();

  useEffect(() => {
    // 公开分享页禁止搜索引擎收录，且避免页面外跳时在 Referer 中带出路径信息。
    document.title = batchId ? '缺陷批次分享' : '缺陷详情';
    const robots = document.createElement('meta');
    robots.name = 'robots';
    robots.content = 'noindex, nofollow';
    const referrer = document.createElement('meta');
    referrer.name = 'referrer';
    referrer.content = 'no-referrer';
    document.head.append(robots, referrer);
    return () => {
      robots.remove();
      referrer.remove();
    };
  }, [batchId]);

  if (batchId) return <PublicDefectBatchView key={batchId} batchId={batchId} />;
  return <PublicSingleDefectView key={shareId} shareId={shareId} />;
}

/**
 * 单条公开缺陷视图：直接采集凭证并渲染详情，不展示批次专属搜索与分页控件。
 */
function PublicSingleDefectView({ shareId }: { shareId: string }) {
  const [tokenState] = useState(() => captureShareToken(shareId));
  const token = tokenState.status === 'present' ? tokenState.token : '';

  return (
    <main className="public-defect">
      <div className="public-defect-main">
        <PublicDefectDetail
          shareId={shareId}
          token={token}
          tokenKey={shareId}
        />
      </div>
    </main>
  );
}

/**
 * 批次公开缺陷视图：管理摘要加载、搜索、严重程度筛选、本地分页、
 * 按 shareId 隔离的修复草稿以及手机端清单/详情往返状态恢复。
 */
function PublicDefectBatchView({ batchId }: { batchId: string }) {
  const [tokenState] = useState(() => captureShareToken(batchId));
  const token = tokenState.status === 'present' ? tokenState.token : '';
  const isMobile = useIsMobileViewport();
  const isMobileRef = useRef(isMobile);
  isMobileRef.current = isMobile;

  const [batch, setBatch] = useState<PublicBatch | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const [keyword, setKeyword] = useState('');
  const [severity, setSeverity] = useState('');
  const [page, setPage] = useState(1);
  const [selectedShareId, setSelectedShareId] = useState('');
  const [mobileView, setMobileView] = useState<'list' | 'detail'>('list');

  // 仅在内存中保存每条缺陷的未提交修复草稿与实时状态覆盖，绝不落本地存储。
  const [drafts, setDrafts] = useState<Record<string, RepairDraft>>({});
  const [statusOverrides, setStatusOverrides] = useState<Record<string, string>>({});

  const detailPaneRef = useRef<HTMLDivElement | null>(null);
  const itemButtonRefs = useRef<Map<string, HTMLButtonElement>>(new Map());
  const mobileReturnRef = useRef<MobileReturnSnapshot | null>(null);
  const pendingRestoreRef = useRef<PendingListRestore | null>(null);

  useEffect(() => {
    if (!token) {
      setError('未检测到访问凭证，请重新使用飞书批次链接进入；为保障安全，页面刷新不会保留凭证。');
      setLoading(false);
      return;
    }

    const controller = new AbortController();
    setLoading(true);
    setError(null);

    publicDefectApi
      .batch(batchId, token, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        setBatch(result);
        document.title = `缺陷批次 · ${result.items.length} 条`;
        // 仅在桌面端默认选中首条；手机端停留在清单时不触发任何详情和访问记录请求。
        if (!isMobileRef.current) {
          setSelectedShareId((current) => current || result.items[0]?.share_id || '');
        }
      })
      .catch((reason) => {
        if (controller.signal.aborted || isCanceledError(reason)) return;
        if (isTokenRejected(reason)) {
          forgetShareToken(batchId);
        }
        setError(friendlyError(reason));
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      });

    return () => {
      controller.abort();
    };
  }, [batchId, token]);

  const batchItems = useMemo(() => batch?.items ?? [], [batch]);
  const severityOptions = useMemo(() => extractSeverityOptions(batchItems), [batchItems]);
  const filteredItems = useMemo(
    () => filterBatchItems(batchItems, keyword, severity),
    [batchItems, keyword, severity],
  );
  const paginated = useMemo(
    () => paginateBatchItems(filteredItems, page, BATCH_PAGE_SIZE),
    [filteredItems, page],
  );
  const adjacent = useMemo(
    () => getAdjacentShareIds(filteredItems, selectedShareId),
    [filteredItems, selectedShareId],
  );

  useEffect(() => {
    // 若用户从手机清单切换到桌面宽屏且尚未选中条目，则自动补选当前可见的首条。
    if (!isMobile && batch && !selectedShareId && batch.items.length > 0) {
      setSelectedShareId(filteredItems[0]?.share_id ?? batch.items[0].share_id);
    }
  }, [isMobile, batch, selectedShareId, filteredItems]);

  useLayoutEffect(() => {
    // 手机端返回清单后，按先恢复滚动位置再无滚动聚焦原条目的顺序复位阅读现场。
    if (!isMobile || mobileView !== 'list' || !pendingRestoreRef.current) return;
    const target = pendingRestoreRef.current;
    pendingRestoreRef.current = null;

    const restore = () => {
      const targetButton = itemButtonRefs.current.get(target.shareId);
      if (target.scrollY !== null) {
        window.scrollTo({ top: target.scrollY, left: 0, behavior: 'auto' });
        targetButton?.focus({ preventScroll: true });
      } else if (targetButton) {
        targetButton.scrollIntoView({ block: 'center', behavior: 'auto' });
        targetButton.focus({ preventScroll: true });
      }
    };

    restore();
    // 再延迟一帧兜底，确保 Ant Design 分页与标签排版稳定后滚动位置不偏移。
    const frameId = window.requestAnimationFrame(restore);
    return () => window.cancelAnimationFrame(frameId);
  }, [isMobile, mobileView, paginated.page]);

  /** 按 shareId 隔离维护未提交修复草稿；提交成功或清空后移除键。 */
  const handleDraftChange = useCallback((shareId: string, next: RepairDraft | null) => {
    setDrafts((previous) => {
      if (!next) {
        if (!(shareId in previous)) return previous;
        const cloned = { ...previous };
        delete cloned[shareId];
        return cloned;
      }
      return { ...previous, [shareId]: next };
    });
  }, []);

  /** 详情读取或修复提交后，用服务端最新 live_status 同步左侧清单状态标签。 */
  const handleStatusChange = useCallback((shareId: string, liveStatus: string) => {
    setStatusOverrides((previous) => {
      if (previous[shareId] === liveStatus) return previous;
      return { ...previous, [shareId]: liveStatus };
    });
  }, []);

  /** 更新搜索关键词并回到第 1 页。 */
  function handleKeywordChange(nextKeyword: string) {
    setKeyword(nextKeyword);
    setPage(1);
  }

  /** 更新严重程度筛选并回到第 1 页。 */
  function handleSeverityChange(nextSeverity: string | undefined) {
    setSeverity(nextSeverity ?? '');
    setPage(1);
  }

  /** 清除全部筛选条件并回到第 1 页。 */
  function handleClearFilters() {
    setKeyword('');
    setSeverity('');
    setPage(1);
  }

  /**
   * 选中清单中的某条缺陷。
   * 桌面端只切换右侧详情并将详情复位到顶部，不扰动左侧清单滚动位置；
   * 手机端记录当前滚动位置与页码后进入全宽详情。
   */
  function handleSelectItem(shareId: string) {
    if (isMobile) {
      mobileReturnRef.current = {
        scrollY: window.scrollY,
        originShareId: shareId,
        originPage: paginated.page,
      };
      setSelectedShareId(shareId);
      setMobileView('detail');
      window.scrollTo({ top: 0, left: 0, behavior: 'auto' });
      return;
    }

    setSelectedShareId(shareId);
    window.requestAnimationFrame(() => {
      const detailPane = detailPaneRef.current;
      if (!detailPane) return;
      detailPane.scrollTop = 0;
      const top = detailPane.getBoundingClientRect().top;
      if (top < 0) {
        detailPane.scrollIntoView({ block: 'start', behavior: 'auto' });
      }
    });
  }

  /** 手机端在详情内切换上一条/下一条，可跨页并回到详情顶部。 */
  function handleMobileStep(nextShareId: string) {
    setSelectedShareId(nextShareId);
    window.scrollTo({ top: 0, left: 0, behavior: 'auto' });
  }

  /** 手机端点击“返回清单”，恢复原页码、滚动位置与焦点（若跨页切换则定位到当前条目所在页）。 */
  function handleMobileBack() {
    const snapshot = mobileReturnRef.current;
    if (snapshot && selectedShareId === snapshot.originShareId) {
      setPage(snapshot.originPage);
      pendingRestoreRef.current = {
        shareId: snapshot.originShareId,
        scrollY: snapshot.scrollY,
      };
    } else if (selectedShareId) {
      const targetPage = pageForShareId(filteredItems, selectedShareId, BATCH_PAGE_SIZE);
      setPage(targetPage);
      pendingRestoreRef.current = {
        shareId: selectedShareId,
        scrollY: null,
      };
    }
    setMobileView('list');
  }

  const hasActiveFilters = Boolean(keyword.trim() || severity);
  const showDetail = Boolean(batch && selectedShareId && (!isMobile || mobileView === 'detail'));
  const showList = !isMobile || mobileView === 'list';

  return (
    <main className="public-defect">
      <div className={`public-defect-batch-container${isMobile ? ' is-mobile' : ''}`}>
        {showList && (
          <aside className="public-defect-batch-sidebar" aria-label="缺陷批次清单">
            <section className="public-defect-card public-defect-batch-panel">
              <div className="public-defect-batch-head">
                <Typography.Text type="secondary" className="public-defect-eyebrow">
                  测试开发平台 · 缺陷批次分享
                </Typography.Text>
                <div className="public-defect-batch-title-row">
                  <Typography.Title level={3} className="public-defect-batch-title">
                    本次分享的缺陷（{batch?.items.length ?? 0}）
                  </Typography.Title>
                  {batch && hasActiveFilters && (
                    <Typography.Text type="secondary" className="public-defect-caption">
                      匹配 {filteredItems.length} 条
                    </Typography.Text>
                  )}
                </div>
              </div>

              {loading && (
                <div className="public-defect-loading-row">
                  <Spin size="small" />
                  <Typography.Text type="secondary">正在读取缺陷清单...</Typography.Text>
                </div>
              )}

              {!loading && error && (
                <Typography.Paragraph type="secondary" role="alert" style={{ marginBottom: 0 }}>
                  {error}
                </Typography.Paragraph>
              )}

              {!loading && batch && (
                <>
                  <div className="public-defect-batch-filters">
                    <Input
                      allowClear
                      prefix={<SearchOutlined />}
                      value={keyword}
                      onChange={(event) => handleKeywordChange(event.target.value)}
                      placeholder="搜索编号或标题"
                      aria-label="搜索缺陷编号或标题"
                    />
                    {severityOptions.length > 0 && (
                      <Select
                        allowClear
                        className="public-defect-severity-select"
                        placeholder="全部严重程度"
                        aria-label="按严重程度筛选"
                        value={severity || undefined}
                        onChange={handleSeverityChange}
                        options={severityOptions.map((label) => ({ label, value: label }))}
                      />
                    )}
                  </div>

                  {filteredItems.length === 0 ? (
                    <div className="public-defect-empty-box">
                      <Empty
                        image={Empty.PRESENTED_IMAGE_SIMPLE}
                        description={hasActiveFilters ? '没有符合筛选条件的缺陷' : '当前批次没有可展示的缺陷'}
                      >
                        {hasActiveFilters && (
                          <Button onClick={handleClearFilters}>清除筛选</Button>
                        )}
                      </Empty>
                    </div>
                  ) : (
                    <>
                      <div className="public-defect-batch-items" role="list">
                        {paginated.items.map((item) => {
                          const isSelected = selectedShareId === item.share_id;
                          const displayStatus = statusOverrides[item.share_id] ?? item.status;
                          const hasDraft = Boolean(drafts[item.share_id]);
                          return (
                            <div key={item.share_id} role="listitem">
                              <button
                                ref={(node) => {
                                  if (node) itemButtonRefs.current.set(item.share_id, node);
                                  else itemButtonRefs.current.delete(item.share_id);
                                }}
                                type="button"
                                data-share-id={item.share_id}
                                aria-current={isSelected ? 'true' : undefined}
                                className={`public-defect-list-item${isSelected ? ' is-selected' : ''}`}
                                onClick={() => handleSelectItem(item.share_id)}
                              >
                                <span className="public-defect-list-item-top">
                                  <span className="public-defect-list-item-no">{item.bug_no}</span>
                                  <span className="public-defect-list-item-tags">
                                    {item.severity_label && (
                                      <Tag color="red" bordered={false}>
                                        {item.severity_label}
                                      </Tag>
                                    )}
                                    {displayStatus && (
                                      <Tag color={STATUS_COLOR[displayStatus] || 'blue'} bordered={false}>
                                        {displayStatus}
                                      </Tag>
                                    )}
                                    {hasDraft && (
                                      <Tag color="gold" bordered={false}>
                                        草稿
                                      </Tag>
                                    )}
                                  </span>
                                </span>
                                <span className="public-defect-list-item-title">
                                  {item.title || '未命名缺陷'}
                                </span>
                              </button>
                            </div>
                          );
                        })}
                      </div>

                      {paginated.total > BATCH_PAGE_SIZE && (
                        <div className="public-defect-batch-pagination">
                          <Pagination
                            size="small"
                            simple={isMobile}
                            current={paginated.page}
                            pageSize={BATCH_PAGE_SIZE}
                            total={paginated.total}
                            showSizeChanger={false}
                            onChange={(nextPage) => setPage(nextPage)}
                          />
                        </div>
                      )}
                    </>
                  )}
                </>
              )}
            </section>
          </aside>
        )}

        {showDetail && (
          <section
            ref={detailPaneRef}
            className="public-defect-batch-detail"
            aria-label="缺陷详情"
          >
            <PublicDefectDetail
              shareId={selectedShareId}
              batchId={batchId}
              token={token}
              tokenKey={batchId}
              draft={drafts[selectedShareId]}
              onDraftChange={handleDraftChange}
              onStatusChange={handleStatusChange}
              mobileNav={
                isMobile
                  ? {
                      index: adjacent.index,
                      total: adjacent.total,
                      prevShareId: adjacent.prevShareId,
                      nextShareId: adjacent.nextShareId,
                      onBack: handleMobileBack,
                      onSelect: handleMobileStep,
                    }
                  : undefined
              }
            />
          </section>
        )}
      </div>
    </main>
  );
}
