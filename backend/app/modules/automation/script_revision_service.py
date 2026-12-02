"""自动化脚本工作区文件版本历史、Unified Diff 对比与一键回滚服务。"""
from __future__ import annotations

import difflib
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.automation.models import ScriptFileRevision
from app.modules.automation.script_fs import (
    assert_no_secret_content,
    atomic_write_text,
    load_workspace_root,
    next_revision_no,
    read_text_file_checked,
    validate_script_rel_path,
)
from app.modules.automation.script_schemas import (
    ScriptFileDiffOut,
    ScriptFileRevisionOut,
    ScriptFileSaveOut,
)
from app.modules.system.service import record_audit


def _resolve_diff_sides(
    db: Session,
    *,
    local_project_id: int,
    target: Path,
    norm_rel: str,
    from_rev: int | None,
    to_rev: int | None,
) -> tuple[str, str, str, str, int | None, int | None]:
    revs = list(
        db.scalars(
            select(ScriptFileRevision)
            .where(ScriptFileRevision.local_project_id == local_project_id, ScriptFileRevision.rel_path == norm_rel)
            .order_by(ScriptFileRevision.revision_no.desc())
        ).all()
    )
    rev_map = {r.revision_no: r for r in revs}

    if from_rev is not None:
        left = rev_map.get(from_rev)
        if left is None:
            raise AppError(404, "SCRIPT_REVISION_NOT_FOUND", f"未找到修订版本 r{from_rev}")
        if to_rev is not None:
            right = rev_map.get(to_rev)
            if right is None:
                raise AppError(404, "SCRIPT_REVISION_NOT_FOUND", f"未找到修订版本 r{to_rev}")
            return left.content_text, right.content_text, f"r{from_rev}", f"r{to_rev}", from_rev, to_rev
        disk_text, _, _, _ = read_text_file_checked(target, norm_rel)
        return left.content_text, disk_text, f"r{from_rev}", "workspace", from_rev, None

    if len(revs) >= 2:
        prev_r, curr_r = revs[1], revs[0]
        return (
            prev_r.content_text,
            curr_r.content_text,
            f"r{prev_r.revision_no}",
            f"r{curr_r.revision_no}",
            prev_r.revision_no,
            curr_r.revision_no,
        )
    if len(revs) == 1:
        disk_text, _, _, _ = read_text_file_checked(target, norm_rel)
        return revs[0].content_text, disk_text, f"r{revs[0].revision_no}", "workspace", revs[0].revision_no, None
    raise AppError(404, "SCRIPT_REVISION_NOT_FOUND", "当前文件尚无历史修订版本可供对比")


def list_revisions(
    db: Session, auth: AuthContext, project_id: int, local_project_id: int, *, rel_path: str
) -> list[ScriptFileRevisionOut]:
    """查询指定脚本文件的历史版本快照列表。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    lp, root = load_workspace_root(db, project_id, local_project_id)
    _, norm_rel = validate_script_rel_path(root, rel_path)
    rows = db.scalars(
        select(ScriptFileRevision)
        .where(ScriptFileRevision.local_project_id == lp.id, ScriptFileRevision.rel_path == norm_rel)
        .order_by(ScriptFileRevision.revision_no.desc())
        .limit(100)
    ).all()
    return [ScriptFileRevisionOut.model_validate(r) for r in rows]


def diff_revisions(
    db: Session,
    auth: AuthContext,
    project_id: int,
    local_project_id: int,
    *,
    rel_path: str,
    from_rev: int | None = None,
    to_rev: int | None = None,
) -> ScriptFileDiffOut:
    """对比两个修订版本（或指定修订版本与当前磁盘文件）的标准 Unified Diff。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    lp, root = load_workspace_root(db, project_id, local_project_id)
    target, norm_rel = validate_script_rel_path(root, rel_path)
    left_text, right_text, left_label, right_label, resolved_from, resolved_to = _resolve_diff_sides(
        db, local_project_id=lp.id, target=target, norm_rel=norm_rel, from_rev=from_rev, to_rev=to_rev
    )
    diff_lines = list(
        difflib.unified_diff(
            left_text.splitlines(),
            right_text.splitlines(),
            fromfile=f"{norm_rel} ({left_label})",
            tofile=f"{norm_rel} ({right_label})",
            lineterm="",
        )
    )
    added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
    return ScriptFileDiffOut(
        rel_path=norm_rel,
        from_label=left_label,
        to_label=right_label,
        from_rev=resolved_from,
        to_rev=resolved_to,
        added_lines=added,
        removed_lines=removed,
        diff_text="\n".join(diff_lines),
    )


def rollback_file(
    db: Session,
    auth: AuthContext,
    project_id: int,
    local_project_id: int,
    *,
    rel_path: str,
    target_rev: int,
    change_note: str = "",
) -> ScriptFileSaveOut:
    """将指定脚本文件一键回滚至历史修订版本，原子覆写磁盘并生成新修订记录。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    lp, root = load_workspace_root(db, project_id, local_project_id)
    target, norm_rel = validate_script_rel_path(root, rel_path)
    rev = db.scalar(
        select(ScriptFileRevision).where(
            ScriptFileRevision.local_project_id == lp.id,
            ScriptFileRevision.rel_path == norm_rel,
            ScriptFileRevision.revision_no == target_rev,
        )
    )
    if rev is None:
        raise AppError(404, "SCRIPT_REVISION_NOT_FOUND", f"未找到修订版本 r{target_rev}")
    assert_no_secret_content(rev.content_text)
    new_sha, size_bytes, updated_at = atomic_write_text(target, rev.content_text)
    rev_no = next_revision_no(db, lp.id, norm_rel)
    new_rev = ScriptFileRevision(
        project_id=project_id,
        local_project_id=lp.id,
        rel_path=norm_rel,
        revision_no=rev_no,
        content_text=rev.content_text,
        content_sha256=new_sha,
        author_user_id=auth.user_id,
        change_note=change_note.strip() or f"回滚至版本 r{target_rev}",
    )
    db.add(new_rev)
    db.flush()
    record_audit(
        db,
        action="script_file.rollback",
        resource_type="script_file",
        resource_id=new_rev.id,
        summary=f"回滚脚本文件：{norm_rel} 至 r{target_rev}（生成 r{rev_no}）",
        detail={"local_project_id": lp.id, "rel_path": norm_rel, "target_rev": target_rev, "revision_no": rev_no},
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
        created=False,
        updated_at=updated_at,
    )
