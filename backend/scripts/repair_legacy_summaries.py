"""历史知识摘要非规范/歧义证据编号扫描与失效修复脚本（K01）。

设计原则：
- 默认仅执行只读扫描（`--dry-run`），传入 `--apply` 时才落库变更；
- 绝不调用任何大模型，纯确定性扫描 `knowledge_summaries.summary_json.evidence_anchors`；
- 对包含非 `ev2:` 编号、编号与规范哈希不一致或锚点结构损坏的历史摘要，
  标记 `verification_status='ambiguous_legacy'`、`generation_status='stale'`、`is_current=False`；
- 完全幂等、可随时中断重启，并以标准 JSON 输出扫描与修复摘要。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

# 支持直接 `python scripts/repair_legacy_summaries.py` 执行时找到 app 包
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.core.database import SessionLocal  # noqa: E402
from app.modules.knowledge.reader_models import KnowledgeSummary  # noqa: E402
from app.modules.knowledge.summaries.extractor import compute_canonical_evidence_id  # noqa: E402

LEGACY_STALE_REASON = "历史摘要包含非规范或可能冲突的证据编号，已标记待重新生成"
_EVIDENCE_ID_PREFIX = "ev2:"


def detect_ambiguous_evidence_reasons(summary_json: dict[str, Any] | None) -> list[str]:
    """确定性检查单条摘要的 `evidence_anchors` 是否存在非规范或歧义证据编号。"""
    if not isinstance(summary_json, dict):
        return []
    anchors = summary_json.get("evidence_anchors")
    if not isinstance(anchors, dict) or not anchors:
        return []

    reasons: list[str] = []
    seen_canonical: dict[str, str] = {}
    for eid, anchor in anchors.items():
        if not isinstance(anchor, dict):
            reasons.append(f"锚点 {eid} 非法字典结构")
            continue
        if not isinstance(eid, str) or not eid.startswith(_EVIDENCE_ID_PREFIX):
            reasons.append(f"存在历史非规范证据编号：{eid}")
            continue
        canonical_id = compute_canonical_evidence_id(anchor)
        if eid != canonical_id:
            reasons.append(f"证据编号 {eid} 与规范锚点哈希 {canonical_id} 不一致")
            continue
        prev = seen_canonical.get(canonical_id)
        if prev is not None and prev != eid:
            reasons.append(f"存在指向同一锚点的重复编号：{prev} 与 {eid}")
        seen_canonical[canonical_id] = eid
    return reasons


def repair_legacy_summaries(
    db: Session,
    *,
    apply: bool = False,
    project_id: int | None = None,
) -> dict[str, Any]:
    """扫描并按需失效包含非规范/歧义证据编号的历史摘要（纯确定性、零模型调用、幂等）。"""
    stmt = select(KnowledgeSummary).order_by(KnowledgeSummary.id.asc())
    if project_id is not None:
        stmt = stmt.where(KnowledgeSummary.project_id == project_id)
    rows = list(db.scalars(stmt).all())

    scanned = len(rows)
    ambiguous_detected = 0
    updated = 0
    skipped_already_repaired = 0
    affected_ids: list[int] = []
    details: list[dict[str, Any]] = []

    for row in rows:
        reasons = detect_ambiguous_evidence_reasons(row.summary_json)
        if not reasons:
            continue
        ambiguous_detected += 1
        already_repaired = (
            row.verification_status == "ambiguous_legacy"
            and row.generation_status == "stale"
            and not row.is_current
        )
        if already_repaired:
            skipped_already_repaired += 1
            continue

        affected_ids.append(row.id)
        details.append({"summary_id": row.id, "scope_key": row.scope_key, "reasons": reasons[:5]})
        if apply:
            row.verification_status = "ambiguous_legacy"
            row.generation_status = "stale"
            row.is_current = False
            row.stale_reason = LEGACY_STALE_REASON
            updated += 1

    if apply and updated > 0:
        db.commit()

    return {
        "dry_run": not apply,
        "scanned": scanned,
        "ambiguous_detected": ambiguous_detected,
        "updated": updated,
        "skipped_already_repaired": skipped_already_repaired,
        "affected_ids": affected_ids,
        "details": details,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="扫描并失效历史非规范/歧义证据编号摘要（默认 dry-run）")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="仅扫描并输出 JSON 报告，不修改数据库（默认行为）",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        default=False,
        help="执行修复：将歧义历史摘要标记为 ambiguous_legacy / stale / is_current=False",
    )
    parser.add_argument(
        "--project-id",
        type=int,
        default=None,
        help="仅扫描指定项目 ID（可选）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """命令行入口：输出 JSON 统计摘要并返回退出码 0。"""
    args = _parse_args(argv)
    apply_changes = bool(args.apply)
    with SessionLocal() as db:
        report = repair_legacy_summaries(db, apply=apply_changes, project_id=args.project_id)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
