/**
 * 多资产与目录作用域上下文辅助工具：
 * - 将目录级 ContextReferenceItem 编码/解码为后端 context_scope_resolver 识别的 typed scopes；
 * - 解析工作台深链参数（?context_type=...&context_ids=1,2,3&recursive=1）生成标准上下文引用。
 */
import type { ContextReferenceItem, PageContextState } from '@/shared/context/PageContext';
import type { ComposerAdvancedSettings } from '../components/ConversationSettingsPopover';
import { knowledgeContextFields } from '../components/ConversationSettingsPopover';

export interface FolderScopeMeta {
  recursive: boolean;
  exclude_ids: number[];
  project_id?: number;
}

export interface TypedScopePayload {
  resource_type: string;
  project_id?: number;
  collection_ids: number[];
  recursive: boolean;
  exclude_ids: number[];
}

const CONTEXT_TYPE_LABELS: Record<string, string> = {
  api_definition: '接口',
  api_collection: '接口目录',
  test_case: '用例',
  test_suite: '用例目录',
  requirement: '需求',
  test_point: '测试点',
  scenario: '业务场景',
  script: '脚本项目',
  defect: '缺陷',
  report: '报告',
  knowledge_document: '知识文档',
  knowledge_base: '知识库',
};

export function encodeFolderScopeRef(params: {
  projectId: number;
  folderId: number;
  folderName: string;
  recursive: boolean;
  excludeIds: number[];
  resourceType?: 'api_collection' | 'test_suite';
}): ContextReferenceItem {
  const rtype = params.resourceType ?? 'api_collection';
  const exclCount = params.excludeIds.length;
  const suffix = [
    params.recursive ? '含子目录' : '仅直属',
    exclCount > 0 ? `排除 ${exclCount} 项` : '',
  ].filter(Boolean).join(' · ');
  const meta: FolderScopeMeta = {
    recursive: params.recursive,
    exclude_ids: params.excludeIds,
    project_id: params.projectId,
  };
  return {
    key: `scope:${rtype}:${params.folderId}`,
    resource_type: rtype,
    resource_id: params.folderId,
    label: `${CONTEXT_TYPE_LABELS[rtype] ?? '目录'} · ${params.folderName}（${suffix}）`,
    path: JSON.stringify(meta),
  };
}

export function decodeFolderScopeMeta(ref: ContextReferenceItem): FolderScopeMeta | null {
  if (ref.resource_type !== 'api_collection' && ref.resource_type !== 'test_suite') return null;
  if (!ref.path) return { recursive: true, exclude_ids: [] };
  try {
    const parsed = JSON.parse(ref.path) as Partial<FolderScopeMeta>;
    const excludeIds = Array.isArray(parsed.exclude_ids)
      ? parsed.exclude_ids.filter((id): id is number => typeof id === 'number' && Number.isFinite(id))
      : [];
    return {
      recursive: parsed.recursive !== false,
      exclude_ids: excludeIds,
      project_id: typeof parsed.project_id === 'number' ? parsed.project_id : undefined,
    };
  } catch {
    return { recursive: true, exclude_ids: [] };
  }
}

/** 将前端 PageContextState + extra_refs（含目录作用域）+ 知识检索设置组装为后端 page_context 负载。 */
export function buildScopedPageContext(
  context: Pick<PageContextState, 'extra_refs'> & Partial<PageContextState>,
  settings?: Partial<ComposerAdvancedSettings>,
): Record<string, unknown> {
  const scopes: TypedScopePayload[] = [];
  const plainRefs: ContextReferenceItem[] = [];

  for (const ref of context.extra_refs) {
    const meta = decodeFolderScopeMeta(ref);
    if (meta && ref.resource_id) {
      scopes.push({
        resource_type: ref.resource_type === 'test_suite' ? 'test_case' : 'api_definition',
        project_id: meta.project_id ?? context.project_id ?? undefined,
        collection_ids: [ref.resource_id],
        recursive: meta.recursive,
        exclude_ids: meta.exclude_ids,
      });
    } else {
      plainRefs.push(ref);
    }
  }

  return {
    ...context,
    extra_refs: plainRefs,
    ...(scopes.length > 0 ? { scopes } : {}),
    ...(settings ? knowledgeContextFields(settings as ComposerAdvancedSettings) : {}),
  };
}

/** 解析 URL 深链上下文参数（?context_type=...&context_ids=1,2,3&recursive=1）。 */
export function parseDeepLinkContextParams(
  searchParams: URLSearchParams,
  projectId: number,
): ContextReferenceItem[] {
  const rawType = (searchParams.get('context_type') ?? '').trim();
  const rawIds = (searchParams.get('context_ids') ?? '').trim();
  if (!rawType || !rawIds) return [];

  const ids = Array.from(
    new Set(
      rawIds
        .split(',')
        .map((s) => Number.parseInt(s.trim(), 10))
        .filter((n) => Number.isFinite(n) && n > 0),
    ),
  );
  if (ids.length === 0) return [];

  const recursive = searchParams.get('recursive') !== '0' && searchParams.get('recursive') !== 'false';
  if (rawType === 'api_collection' || rawType === 'test_suite') {
    return ids.map((id) =>
      encodeFolderScopeRef({
        projectId,
        folderId: id,
        folderName: `#${id}`,
        recursive,
        excludeIds: [],
        resourceType: rawType,
      }),
    );
  }

  const labelPrefix = CONTEXT_TYPE_LABELS[rawType] ?? rawType;
  return ids.map((id) => ({
    key: `${rawType}:${id}`,
    resource_type: rawType,
    resource_id: id,
    label: `${labelPrefix} #${id}`,
  }));
}

/** 将已挂载的 ContextReferenceItem 列表还原为多选器草稿状态。 */
export function hydratePickerDraft(selectedRefs: ContextReferenceItem[]): {
  refs: Map<string, ContextReferenceItem>;
  folders: Map<number, { id: number; name: string }>;
  recursive: boolean;
  excludedApiIds: Set<number>;
} {
  const refs = new Map<string, ContextReferenceItem>();
  const folders = new Map<number, { id: number; name: string }>();
  let recursive = true;
  const excludedApiIds = new Set<number>();
  for (const ref of selectedRefs) {
    const meta = decodeFolderScopeMeta(ref);
    if (meta && ref.resource_type === 'api_collection' && ref.resource_id) {
      const cleanName = ref.label.replace(/^接口目录\s*·\s*/, '').replace(/（.*）$/, '') || `#${ref.resource_id}`;
      folders.set(ref.resource_id, { id: ref.resource_id, name: cleanName });
      recursive = meta.recursive;
      meta.exclude_ids.forEach((id) => excludedApiIds.add(id));
    } else {
      refs.set(ref.key, ref);
    }
  }
  return { refs, folders, recursive, excludedApiIds };
}
