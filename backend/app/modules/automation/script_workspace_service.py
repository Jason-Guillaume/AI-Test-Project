"""自动化脚本工作区真实文件服务门面（文件树、读写、乐观锁保存、重命名、删除、全文搜索、版本/Diff/回滚与运行）。"""
from __future__ import annotations

import hashlib

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.automation.models import ScriptFileRevision
from app.modules.automation.runner_utils import mask_sensitive_text
from app.modules.automation.script_fs import (
    assert_no_secret_content,
    atomic_write_text,
    build_tree_nodes,
    iter_safe_text_files,
    load_workspace_root,
    next_revision_no,
    read_text_file_checked,
    validate_script_rel_path,
)
from app.modules.automation.script_revision_service import diff_revisions, list_revisions, rollback_file
from app.modules.automation.script_runner import run_script_file
from app.modules.automation.script_schemas import (
    ScriptFileContentOut,
    ScriptFileDeleteOut,
    ScriptFileNode,
    ScriptFileRenameOut,
    ScriptFileSaveOut,
    ScriptSearchMatchOut,
    ScriptSearchOut,
)
from app.modules.system.service import record_audit


def list_file_tree(
    db: Session, auth: AuthContext, project_id: int, local_project_id: int, subpath: str = ""
) -> list[ScriptFileNode]:
    """列出授权本地项目工作区内的受控文件树（自动跳过依赖与缓存目录）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    _, root = load_workspace_root(db, project_id, local_project_id)
    target, _ = validate_script_rel_path(root, subpath, allow_root=True)
    if not target.exists() or not target.is_dir():
        raise AppError(404, "DIRECTORY_NOT_FOUND", f"目录不存在：{subpath or '.'}")
    return build_tree_nodes(root, target, [0])


def read_file(
    db: Session, auth: AuthContext, project_id: int, local_project_id: int, rel_path: str
) -> ScriptFileContentOut:
    """读取受控工作区内的文本脚本文件（限 <= 1MB），返回内容、SHA-256 与最新修订号。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    lp, root = load_workspace_root(db, project_id, local_project_id)
    target, norm_rel = validate_script_rel_path(root, rel_path)
    text, sha256, size_bytes, updated_at = read_text_file_checked(target, norm_rel)
    latest_rev = db.scalar(
        select(func.max(ScriptFileRevision.revision_no)).where(
            ScriptFileRevision.local_project_id == lp.id,
            ScriptFileRevision.rel_path == norm_rel,
        )
    )
    return ScriptFileContentOut(
        rel_path=norm_rel,
        content=text,
        sha256=sha256,
        size_bytes=size_bytes,
        latest_revision=int(latest_rev or 0),
        updated_at=updated_at,
    )


def save_file(
    db: Session,
    auth: AuthContext,
    project_id: int,
    local_project_id: int,
    *,
    rel_path: str,
    content: str,
    expected_sha256: str | None = None,
    change_note: str = "",
) -> ScriptFileSaveOut:
    """原子新建或更新受控脚本文件，校验乐观锁 SHA-256 并落库修订记录与审计日志。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    lp, root = load_workspace_root(db, project_id, local_project_id)
    target, norm_rel = validate_script_rel_path(root, rel_path)
    if target.exists() and target.is_dir():
        raise AppError(400, "INVALID_FILE_PATH", f"目标路径是目录而非文件：{norm_rel}")
    assert_no_secret_content(content)

    existed = target.exists()
    if existed:
        current_sha = hashlib.sha256(target.read_bytes()).hexdigest()
        if expected_sha256 is not None and expected_sha256 != current_sha:
            raise AppError(409, "FILE_VERSION_CONFLICT", "脚本文件已被他人修改，请刷新对比合并后再保存")
    elif expected_sha256:
        raise AppError(409, "FILE_VERSION_CONFLICT", "目标文件不存在或已被移除，与预期版本哈希不一致")

    new_sha, size_bytes, updated_at = atomic_write_text(target, content)
    rev_no = next_revision_no(db, lp.id, norm_rel)
    rev = ScriptFileRevision(
        project_id=project_id,
        local_project_id=lp.id,
        rel_path=norm_rel,
        revision_no=rev_no,
        content_text=content,
        content_sha256=new_sha,
        author_user_id=auth.user_id,
        change_note=change_note.strip() or ("新建脚本文件" if not existed else "更新脚本文件"),
    )
    db.add(rev)
    db.flush()
    record_audit(
        db,
        action="script_file.save",
        resource_type="script_file",
        resource_id=rev.id,
        summary=f"{'新建' if not existed else '保存'}脚本文件：{norm_rel} (r{rev_no})",
        detail={"local_project_id": lp.id, "rel_path": norm_rel, "revision_no": rev_no, "sha256": new_sha},
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    return ScriptFileSaveOut(
        rel_path=norm_rel,
        sha256=new_sha,
        size_bytes=size_bytes,
        revision_no=rev_no,
        created=not existed,
        updated_at=updated_at,
    )


def rename_file(
    db: Session,
    auth: AuthContext,
    project_id: int,
    local_project_id: int,
    *,
    old_path: str,
    new_path: str,
) -> ScriptFileRenameOut:
    """在受控工作区边界内重命名或移动脚本文件，同步迁移版本历史并记录审计日志。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    lp, root = load_workspace_root(db, project_id, local_project_id)
    src, norm_old = validate_script_rel_path(root, old_path)
    dst, norm_new = validate_script_rel_path(root, new_path)
    if not src.exists() or not src.is_file():
        raise AppError(404, "SCRIPT_FILE_NOT_FOUND", f"源文件不存在：{norm_old}")
    if norm_old == norm_new:
        return ScriptFileRenameOut(old_path=norm_old, new_path=norm_new, renamed=False)
    if dst.exists():
        raise AppError(409, "FILE_ALREADY_EXISTS", f"目标路径已存在：{norm_new}")

    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    db.execute(
        update(ScriptFileRevision)
        .where(ScriptFileRevision.local_project_id == lp.id, ScriptFileRevision.rel_path == norm_old)
        .values(rel_path=norm_new)
    )
    record_audit(
        db,
        action="script_file.rename",
        resource_type="script_file",
        resource_id=lp.id,
        summary=f"重命名脚本文件：{norm_old} -> {norm_new}",
        detail={"local_project_id": lp.id, "old_path": norm_old, "new_path": norm_new},
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    return ScriptFileRenameOut(old_path=norm_old, new_path=norm_new, renamed=True)


def delete_file(
    db: Session, auth: AuthContext, project_id: int, local_project_id: int, *, rel_path: str
) -> ScriptFileDeleteOut:
    """受控删除脚本文件并写入审计日志（保留历史版本快照便于追溯）。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    lp, root = load_workspace_root(db, project_id, local_project_id)
    target, norm_rel = validate_script_rel_path(root, rel_path)
    if not target.exists():
        raise AppError(404, "SCRIPT_FILE_NOT_FOUND", f"文件不存在：{norm_rel}")
    if target.is_dir():
        raise AppError(400, "CANNOT_DELETE_DIRECTORY", "仅支持删除单个受控脚本文件")
    target.unlink()
    record_audit(
        db,
        action="script_file.delete",
        resource_type="script_file",
        resource_id=lp.id,
        summary=f"删除脚本文件：{norm_rel}",
        detail={"local_project_id": lp.id, "rel_path": norm_rel},
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    return ScriptFileDeleteOut(rel_path=norm_rel, deleted=True)


def search_files(
    db: Session,
    auth: AuthContext,
    project_id: int,
    local_project_id: int,
    *,
    query: str,
    limit: int = 50,
) -> ScriptSearchOut:
    """在受控本地项目文本文件内执行大小写不敏感全文搜索（脱敏并限制匹配数）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    _, root = load_workspace_root(db, project_id, local_project_id)
    needle = query.strip().lower()
    if not needle:
        raise AppError(400, "EMPTY_SEARCH_QUERY", "搜索关键词不能为空")
    max_matches = min(max(int(limit), 1), 200)
    matches: list[ScriptSearchMatchOut] = []
    for fpath, rel in iter_safe_text_files(root):
        try:
            raw = fpath.read_bytes()
            if b"\x00" in raw:
                continue
            text = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for idx, line in enumerate(text.splitlines(), start=1):
            if needle in line.lower():
                if len(matches) >= max_matches:
                    return ScriptSearchOut(query=query, total=len(matches), truncated=True, matches=matches)
                matches.append(
                    ScriptSearchMatchOut(
                        rel_path=rel, line_no=idx, line_text=mask_sensitive_text(line[:300])
                    )
                )
    return ScriptSearchOut(query=query, total=len(matches), truncated=False, matches=matches)


class ScriptWorkspaceService:
    """自动化脚本工作区真实文件与运行服务门面。"""

    list_file_tree = staticmethod(list_file_tree)
    read_file = staticmethod(read_file)
    save_file = staticmethod(save_file)
    rename_file = staticmethod(rename_file)
    delete_file = staticmethod(delete_file)
    search_files = staticmethod(search_files)
    list_revisions = staticmethod(list_revisions)
    diff_revisions = staticmethod(diff_revisions)
    rollback_file = staticmethod(rollback_file)
    run_script_file = staticmethod(run_script_file)


__all__ = [
    "ScriptWorkspaceService",
    "delete_file",
    "diff_revisions",
    "list_file_tree",
    "list_revisions",
    "read_file",
    "rename_file",
    "rollback_file",
    "run_script_file",
    "save_file",
    "search_files",
]
