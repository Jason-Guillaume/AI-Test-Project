#!/usr/bin/env python3
"""下线测试计划前的只读盘点、快照导出与可选执行集映射预览脚本（B0）。

严格只读访问数据库：
1. 导出既有 test_plans、test_plan_items 与历史 test_runs（按 plan_id 统计）并计算 SHA-256 校验和；
2. 可选输出 --mapping-preview：按项目作用域去重生成建议执行集映射与未映射条目清单；
3. 绝不自动创建执行集，绝不静默触发任何运行，绝不修改或删除历史运行与报告数据。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _canonical_sha256(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _table_exists(conn: Any, table_name: str) -> bool:
    return bool(conn.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": f"public.{table_name}"}).scalar())


def _build_mapping_preview(
    plans: list[dict[str, Any]],
    items: list[dict[str, Any]],
    active_cases: dict[int, int],
) -> dict[str, Any]:
    """按项目作用域去重生成建议执行集映射预览，并显式列出未映射条目。"""
    items_by_plan: dict[int, list[dict[str, Any]]] = {}
    for item in items:
        items_by_plan.setdefault(int(item["plan_id"]), []).append(item)

    candidates: list[dict[str, Any]] = []
    unmapped: list[dict[str, Any]] = []
    for plan in plans:
        pid = int(plan["id"])
        proj_id = int(plan["project_id"])
        seen: set[int] = set()
        valid_cases: list[int] = []
        for item in items_by_plan.get(pid, []):
            cid = item.get("case_id")
            if cid is None:
                unmapped.append({"plan_id": pid, "item_id": item["id"], "reason": "缺少用例引用"})
                continue
            cid_int = int(cid)
            if cid_int not in active_cases:
                unmapped.append({"plan_id": pid, "item_id": item["id"], "case_id": cid_int, "reason": "用例已删除或不存在"})
                continue
            if active_cases[cid_int] != proj_id:
                unmapped.append({"plan_id": pid, "item_id": item["id"], "case_id": cid_int, "reason": "跨项目用例引用"})
                continue
            if cid_int in seen:
                continue
            seen.add(cid_int)
            valid_cases.append(cid_int)
        if valid_cases:
            candidates.append({
                "source_plan_id": pid,
                "project_id": proj_id,
                "suggested_set_name": f"{plan['name']}（迁移参考）"[:200],
                "deduplicated_case_ids": valid_cases,
                "case_count": len(valid_cases),
            })
        else:
            unmapped.append({"plan_id": pid, "reason": "计划下无有效同项目活跃用例，不建议迁移为执行集"})
    return {"candidate_execution_sets": candidates, "unmapped_items": unmapped}


def export_legacy_plans(database_url: str, *, include_mapping_preview: bool = False) -> dict[str, Any]:
    """只读导出既有测试计划元数据、历史运行关联计数与 SHA-256 校验和。"""
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            has_plans = _table_exists(conn, "test_plans")
            has_items = _table_exists(conn, "test_plan_items")
            plans = [dict(r) for r in conn.execute(text("SELECT * FROM test_plans ORDER BY id ASC")).mappings().all()] if has_plans else []
            items = [dict(r) for r in conn.execute(text("SELECT * FROM test_plan_items ORDER BY id ASC")).mappings().all()] if has_items else []
            run_rows = [
                dict(r)
                for r in conn.execute(
                    text(
                        "SELECT plan_id, COUNT(*) AS run_count, MIN(created_at) AS first_run_at, MAX(created_at) AS last_run_at "
                        "FROM test_runs WHERE plan_id IS NOT NULL GROUP BY plan_id ORDER BY plan_id ASC"
                    )
                ).mappings().all()
            ]
            active_cases = {
                int(r["id"]): int(r["project_id"])
                for r in conn.execute(text("SELECT id, project_id FROM test_cases WHERE deleted_at IS NULL")).mappings().all()
            }
    finally:
        engine.dispose()

    snapshot: dict[str, Any] = {
        "exported_at": datetime.now(UTC).isoformat(),
        "tables_present": {"test_plans": has_plans, "test_plan_items": has_items},
        "counts": {
            "test_plans": len(plans),
            "test_plan_items": len(items),
            "historical_plan_runs": sum(int(r["run_count"]) for r in run_rows),
            "plans_with_runs": len(run_rows),
        },
        "checksums": {
            "test_plans_sha256": _canonical_sha256(plans),
            "test_plan_items_sha256": _canonical_sha256(items),
            "historical_runs_sha256": _canonical_sha256(run_rows),
        },
        "plans": plans,
        "plan_items": items,
        "historical_run_refs": run_rows,
    }
    if include_mapping_preview:
        snapshot["mapping_preview"] = _build_mapping_preview(plans, items, active_cases)
    return snapshot


def main() -> int:
    parser = argparse.ArgumentParser(description="下线测试计划前只读导出快照与执行集映射预览")
    parser.add_argument("--database-url", default="", help="目标数据库连接串，默认读取 app.core.config.settings.DATABASE_URL")
    parser.add_argument("--output", default="", help="输出 JSON 文件路径，留空打印到标准输出")
    parser.add_argument("--mapping-preview", action="store_true", help="附加可选执行集映射预览（仅建议，不落库）")
    args = parser.parse_args()

    db_url = args.database_url
    if not db_url:
        from app.core.config import settings
        db_url = settings.DATABASE_URL

    data = export_legacy_plans(db_url, include_mapping_preview=args.mapping_preview)
    rendered = json.dumps(data, ensure_ascii=False, indent=2, default=str)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
        print(f"已导出历史测试计划快照至 {out_path}（计划 {data['counts']['test_plans']} 个，历史运行 {data['counts']['historical_plan_runs']} 次）")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
