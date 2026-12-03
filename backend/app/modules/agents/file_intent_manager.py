"""F5 脚本与多文件发布两阶段意向登记、原子提交与中断补偿管理器。

核心保障：
- 写盘前在独立短事务中落库 `SuperAgentFileWriteIntent(status="staged")` 并备份原文件内容；
- 若数据库外层提交失败或进程崩溃中断，可确定性恢复原文件或删除新建文件并标记 `compensated`；
- 绝不在文件状态不确定时标记数据库入库成功。
"""
from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.core.database import SessionLocal
from app.modules.agents.closure_models import SuperAgentFileWriteIntent

_BACKUP_DIR = Path(tempfile.gettempdir()) / "atp_file_intent_backups"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stage_script_write_intent(
    *,
    project_id: int,
    artifact_id: int,
    revision_no: int,
    item_id: str,
    target_path: Path,
    new_content: str,
) -> int:
    """在独立短事务中记录文件写入意向并持久化原文件备份，返回 intent_id。"""
    existed = target_path.exists() and target_path.is_file()
    prev_sha = ""
    backup_path_str = ""
    if existed:
        prev_bytes = target_path.read_bytes()
        prev_sha = _sha256_bytes(prev_bytes)
        _BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        backup_file = _BACKUP_DIR / f"art-{artifact_id}-r{revision_no}-{item_id}-{prev_sha[:12]}.bak"
        backup_file.write_bytes(prev_bytes)
        backup_path_str = str(backup_file)

    new_sha = _sha256_bytes(new_content.encode("utf-8"))
    with SessionLocal() as side:
        intent = SuperAgentFileWriteIntent(
            project_id=project_id,
            artifact_id=artifact_id,
            revision_no=revision_no,
            item_id=item_id,
            target_path=str(target_path),
            existed_before=existed,
            previous_content_sha256=prev_sha,
            backup_storage_path=backup_path_str,
            new_content_sha256=new_sha,
            status="staged",
        )
        side.add(intent)
        side.commit()
        return intent.id


def mark_file_intent_status(intent_id: int, status: str, *, error_message: str = "") -> None:
    """在独立短事务中更新文件写入意向状态（written / committed / compensated / failed）。"""
    with SessionLocal() as side:
        intent = side.get(SuperAgentFileWriteIntent, intent_id)
        if intent is None:
            return
        intent.status = status
        if error_message:
            intent.error_message = error_message[:1000]
        side.commit()


def _atomic_restore_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".restore-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def compensate_file_intents(intent_ids: list[int], reason: str = "") -> list[dict[str, Any]]:
    """按逆序确定性补偿未提交的文件写入意向：恢复旧文件内容或删除新建文件。"""
    results: list[dict[str, Any]] = []
    if not intent_ids:
        return results
    with SessionLocal() as side:
        for iid in reversed(intent_ids):
            intent = side.get(SuperAgentFileWriteIntent, iid)
            if intent is None or intent.status in {"committed", "compensated"}:
                continue
            target = Path(intent.target_path)
            try:
                if intent.existed_before and intent.backup_storage_path:
                    backup = Path(intent.backup_storage_path)
                    if backup.exists():
                        _atomic_restore_bytes(target, backup.read_bytes())
                elif not intent.existed_before and target.exists():
                    target.unlink()
                intent.status = "compensated"
                intent.error_message = reason[:1000]
                results.append({"intent_id": iid, "target_path": intent.target_path, "status": "compensated"})
            except Exception as exc:  # noqa: BLE001
                intent.status = "failed"
                intent.error_message = f"补偿失败：{exc}"[:1000]
                results.append({"intent_id": iid, "target_path": intent.target_path, "status": "failed", "error": str(exc)})
        side.commit()
    return results


def reconcile_pending_file_intents(project_id: int) -> list[dict[str, Any]]:
    """巡检并补偿遗留的 staged/written 崩溃意向，确保文件与数据库状态一致。"""
    with SessionLocal() as side:
        ids = list(
            side.scalars(
                select(SuperAgentFileWriteIntent.id)
                .where(
                    SuperAgentFileWriteIntent.project_id == project_id,
                    SuperAgentFileWriteIntent.status.in_(["staged", "written"]),
                )
                .order_by(SuperAgentFileWriteIntent.id.asc())
            ).all()
        )
    return compensate_file_intents(ids, reason="崩溃恢复巡检自动补偿未提交文件写入")
