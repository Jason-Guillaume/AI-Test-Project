"""缺陷统计与趋势分析服务。"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.defects.models import Defect
from app.modules.defects.schemas import DefectAnalyticsOut, DefectTrendPoint
from app.modules.system.models import User


class DefectAnalyticsService:
    """项目缺陷多维分布与每日新建/修复/关闭趋势统计服务。"""

    @staticmethod
    def get_analytics(
        db: Session, auth: AuthContext, project_id: int, *, days: int = 14
    ) -> DefectAnalyticsOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(Defect).where(Defect.project_id == project_id, Defect.deleted_at.is_(None))
        ).all()

        by_status: Counter[str] = Counter()
        by_severity: Counter[str] = Counter()
        by_priority: Counter[str] = Counter()
        by_category: Counter[str] = Counter()
        by_assignee_counter: Counter[int | None] = Counter()

        for d in rows:
            by_status[d.status] += 1
            by_severity[d.severity] += 1
            by_priority[d.priority] += 1
            by_category[d.category] += 1
            by_assignee_counter[d.assignee_user_id] += 1

        assignee_ids = [uid for uid in by_assignee_counter if uid is not None]
        user_map: dict[int, str] = {}
        if assignee_ids:
            for u in db.scalars(select(User).where(User.id.in_(assignee_ids))).all():
                user_map[u.id] = u.full_name or u.username

        by_assignee = [
            {
                "assignee_user_id": uid,
                "assignee_name": user_map.get(uid, "未分配") if uid is not None else "未分配",
                "count": count,
            }
            for uid, count in by_assignee_counter.most_common()
        ]

        # 按 UTC 日期构建近 days 天的新建/已修复/已关闭趋势
        today = datetime.now(UTC).date()
        date_keys = [(today - timedelta(days=offset)).isoformat() for offset in range(days - 1, -1, -1)]
        created_by_day: dict[str, int] = defaultdict(int)
        resolved_by_day: dict[str, int] = defaultdict(int)
        closed_by_day: dict[str, int] = defaultdict(int)

        for d in rows:
            c_day = d.created_at.astimezone(UTC).date().isoformat()
            if c_day in date_keys:
                created_by_day[c_day] += 1
            u_day = d.updated_at.astimezone(UTC).date().isoformat()
            if u_day in date_keys:
                if d.status in {"已修复", "待复测"}:
                    resolved_by_day[u_day] += 1
                elif d.status == "已关闭":
                    closed_by_day[u_day] += 1

        trend = [
            DefectTrendPoint(
                date=day,
                created_count=created_by_day[day],
                resolved_count=resolved_by_day[day],
                closed_count=closed_by_day[day],
            )
            for day in date_keys
        ]

        closed_count = by_status.get("已关闭", 0) + by_status.get("已拒绝", 0)
        resolved_count = by_status.get("已修复", 0) + by_status.get("待复测", 0)
        open_count = len(rows) - closed_count

        return DefectAnalyticsOut(
            total_count=len(rows),
            open_count=open_count,
            resolved_count=resolved_count,
            closed_count=closed_count,
            by_status=dict(by_status),
            by_severity=dict(by_severity),
            by_priority=dict(by_priority),
            by_category=dict(by_category),
            by_assignee=by_assignee,
            trend=trend,
        )
