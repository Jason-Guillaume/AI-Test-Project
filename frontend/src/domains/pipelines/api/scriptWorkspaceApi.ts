/**
 * 自动化脚本工作区 API 封装：覆盖本地项目列表、文件树、文件读写、乐观锁保存、
 * 重命名、删除、全文搜索、版本历史、差异对比、回滚与受控单脚本运行全部真实后端接口。
 */
import { httpClient } from '@/shared/api/httpClient';
import type { Schemas } from '@/shared/api/types';
import type { SupportedCodeLanguage } from '@/shared/components/CodeEditor';

export type LocalProjectOut = Schemas['LocalProjectOut'];
export type ScriptFileNode = Schemas['ScriptFileNode'];
export type ScriptFileContentOut = Schemas['ScriptFileContentOut'];
export type ScriptFileSaveOut = Schemas['ScriptFileSaveOut'];
export type ScriptFileRenameOut = Schemas['ScriptFileRenameOut'];
export type ScriptFileDeleteOut = Schemas['ScriptFileDeleteOut'];
export type ScriptSearchMatchOut = Schemas['ScriptSearchMatchOut'];
export type ScriptSearchOut = Schemas['ScriptSearchOut'];
export type ScriptFileRevisionOut = Schemas['ScriptFileRevisionOut'];
export type ScriptFileDiffOut = Schemas['ScriptFileDiffOut'];
export type ScriptRunOut = Schemas['ScriptRunOut'];

export interface ScriptFileSavePayload {
  rel_path: string;
  content: string;
  expected_sha256?: string | null;
  change_note?: string;
}

export interface ScriptFileRollbackPayload {
  rel_path: string;
  target_rev: number;
  change_note?: string;
}

export interface ScriptRunPayload {
  rel_path: string;
  environment_id?: number | null;
  timeout_seconds?: number;
}

export const scriptWorkspaceApi = {
  listLocalProjects: (projectId: number) =>
    httpClient.get<LocalProjectOut[]>(`/projects/${projectId}/local-projects`).then((r) => r.data),

  listFiles: (projectId: number, localProjectId: number, subpath = '') =>
    httpClient
      .get<ScriptFileNode[]>(`/projects/${projectId}/local-projects/${localProjectId}/files`, {
        params: subpath ? { subpath } : undefined,
      })
      .then((r) => r.data),

  readFile: (projectId: number, localProjectId: number, relPath: string) =>
    httpClient
      .get<ScriptFileContentOut>(`/projects/${projectId}/local-projects/${localProjectId}/files/content`, {
        params: { rel_path: relPath },
      })
      .then((r) => r.data),

  saveFile: (projectId: number, localProjectId: number, body: ScriptFileSavePayload) =>
    httpClient
      .put<ScriptFileSaveOut>(`/projects/${projectId}/local-projects/${localProjectId}/files/content`, {
        rel_path: body.rel_path,
        content: body.content,
        expected_sha256: body.expected_sha256 ?? null,
        change_note: body.change_note ?? '',
      })
      .then((r) => r.data),

  renameFile: (projectId: number, localProjectId: number, oldPath: string, newPath: string) =>
    httpClient
      .post<ScriptFileRenameOut>(`/projects/${projectId}/local-projects/${localProjectId}/files/rename`, {
        old_path: oldPath,
        new_path: newPath,
      })
      .then((r) => r.data),

  deleteFile: (projectId: number, localProjectId: number, relPath: string) =>
    httpClient
      .delete<ScriptFileDeleteOut>(`/projects/${projectId}/local-projects/${localProjectId}/files/content`, {
        params: { rel_path: relPath },
      })
      .then((r) => r.data),

  searchFiles: (projectId: number, localProjectId: number, query: string, limit = 50) =>
    httpClient
      .get<ScriptSearchOut>(`/projects/${projectId}/local-projects/${localProjectId}/files/search`, {
        params: { query, limit },
      })
      .then((r) => r.data),

  listRevisions: (projectId: number, localProjectId: number, relPath: string) =>
    httpClient
      .get<ScriptFileRevisionOut[]>(`/projects/${projectId}/local-projects/${localProjectId}/files/revisions`, {
        params: { rel_path: relPath },
      })
      .then((r) => r.data),

  diffRevisions: (
    projectId: number,
    localProjectId: number,
    relPath: string,
    fromRev?: number,
    toRev?: number,
  ) =>
    httpClient
      .get<ScriptFileDiffOut>(`/projects/${projectId}/local-projects/${localProjectId}/files/diff`, {
        params: {
          rel_path: relPath,
          ...(fromRev !== undefined ? { from_rev: fromRev } : {}),
          ...(toRev !== undefined ? { to_rev: toRev } : {}),
        },
      })
      .then((r) => r.data),

  rollbackFile: (projectId: number, localProjectId: number, body: ScriptFileRollbackPayload) =>
    httpClient
      .post<ScriptFileSaveOut>(`/projects/${projectId}/local-projects/${localProjectId}/files/rollback`, {
        rel_path: body.rel_path,
        target_rev: body.target_rev,
        change_note: body.change_note ?? '',
      })
      .then((r) => r.data),

  runScript: (projectId: number, localProjectId: number, body: ScriptRunPayload) =>
    httpClient
      .post<ScriptRunOut>(`/projects/${projectId}/local-projects/${localProjectId}/run-script`, {
        rel_path: body.rel_path,
        environment_id: body.environment_id ?? null,
        timeout_seconds: body.timeout_seconds ?? 60,
      })
      .then((r) => r.data),
};

/** 根据脚本文件扩展名识别 Monaco 高亮语言。 */
export function detectScriptLanguage(relPath?: string | null): SupportedCodeLanguage {
  if (!relPath) return 'plaintext';
  const ext = relPath.toLowerCase().split('.').pop() ?? '';
  const map: Record<string, SupportedCodeLanguage> = {
    py: 'python',
    ts: 'typescript',
    tsx: 'typescript',
    js: 'javascript',
    jsx: 'javascript',
    mjs: 'javascript',
    cjs: 'javascript',
    json: 'json',
    yml: 'yaml',
    yaml: 'yaml',
    sh: 'shell',
    bash: 'shell',
    zsh: 'shell',
    md: 'markdown',
    xml: 'xml',
  };
  return map[ext] ?? 'plaintext';
}

/** 将后端返回的 Unified Diff 文本还原为左右两侧文本，供 Monaco DiffEditor 并排渲染。 */
export function parseUnifiedDiffToSides(diffText: string): { original: string; modified: string } {
  if (!diffText.trim()) return { original: '', modified: '' };
  const origLines: string[] = [];
  const modLines: string[] = [];
  for (const line of diffText.split(/\r?\n/)) {
    if (line.startsWith('--- ') || line.startsWith('+++ ')) continue;
    if (line.startsWith('@@')) {
      origLines.push(line);
      modLines.push(line);
    } else if (line.startsWith('-')) {
      origLines.push(line.slice(1));
    } else if (line.startsWith('+')) {
      modLines.push(line.slice(1));
    } else if (line.startsWith(' ')) {
      origLines.push(line.slice(1));
      modLines.push(line.slice(1));
    }
  }
  return { original: origLines.join('\n'), modified: modLines.join('\n') };
}
