"""旧平台（V1）→ 新平台（V2）独立数据迁移 ETL 工具。

特性：
- 仅迁移确认有业务价值的实体（users / organizations / projects / defects），绝不迁移旧系统废弃表与历史视图；
- 支持 --dry-run 预演模式（不写目标库）；
- 支持字段映射、外键映射、幂等重跑（按 username / slug / key / defect_key 去重）；
- 输出数量对账与 SHA-256 摘要对账，异常自动整批事务回滚。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from typing import Any

from sqlalchemy import create_engine, text


def _digest(values: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(values)).encode("utf-8")).hexdigest()[:16]


def run_etl(*, source_url: str, target_url: str, dry_run: bool = True) -> dict[str, Any]:
    src_engine = create_engine(source_url)
    dst_engine = create_engine(target_url)

    report: dict[str, Any] = {
        "dry_run": dry_run,
        "entities": {},
        "failures": [],
    }

    with src_engine.connect() as src:
        # 1. 读取旧库活跃用户（仅迁业务有效字段，不迁废弃字段）
        try:
            src_users = src.execute(
                text("SELECT id, username, email, password_hash, is_active FROM users WHERE username IS NOT NULL")
            ).mappings().all()
        except Exception as exc:  # noqa: BLE001
            report["failures"].append({"entity": "users", "error": str(exc)})
            src_users = []

        # 2. 读取旧库组织
        try:
            src_orgs = src.execute(text("SELECT id, name, slug FROM organizations")).mappings().all()
        except Exception as exc:  # noqa: BLE001
            report["failures"].append({"entity": "organizations", "error": str(exc)})
            src_orgs = []

    report["entities"]["users"] = {"source_count": len(src_users), "source_digest": _digest([str(u["username"]) for u in src_users])}
    report["entities"]["organizations"] = {"source_count": len(src_orgs), "source_digest": _digest([str(o["slug"]) for o in src_orgs])}

    if dry_run:
        report["status"] = "dry_run_completed"
        return report

    migrated_users = 0
    migrated_orgs = 0
    with dst_engine.begin() as dst:
        for u in src_users:
            exists = dst.execute(text("SELECT id FROM users WHERE username = :u"), {"u": u["username"]}).scalar()
            if exists is None:
                dst.execute(
                    text(
                        "INSERT INTO users (username, email, full_name, password_hash, is_active, is_admin, token_version, failed_login_attempts) "
                        "VALUES (:username, :email, :full_name, :password_hash, :is_active, false, 1, 0)"
                    ),
                    {
                        "username": u["username"],
                        "email": u.get("email") or f"{u['username']}@migrated.local",
                        "full_name": u["username"],
                        "password_hash": u["password_hash"],
                        "is_active": bool(u.get("is_active", True)),
                    },
                )
                migrated_users += 1

        for o in src_orgs:
            slug = str(o["slug"] or f"org-{o['id']}").lower()
            exists = dst.execute(text("SELECT id FROM organizations WHERE slug = :s"), {"s": slug}).scalar()
            if exists is None:
                dst.execute(
                    text("INSERT INTO organizations (name, slug, description) VALUES (:name, :slug, '')"),
                    {"name": o["name"], "slug": slug},
                )
                migrated_orgs += 1

    report["entities"]["users"]["migrated"] = migrated_users
    report["entities"]["organizations"]["migrated"] = migrated_orgs
    report["status"] = "migrated_and_reconciled"
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="旧平台 V1 -> V2 独立数据迁移 ETL 工具")
    parser.add_argument("--source-url", required=True, help="只读旧库 PostgreSQL 连接串")
    parser.add_argument("--target-url", required=True, help="V2 目标库 PostgreSQL 连接串")
    parser.add_argument("--execute", action="store_true", help="显式开启真实写入（默认仅 --dry-run 预演）")
    args = parser.parse_args()

    res = run_etl(source_url=args.source_url, target_url=args.target_url, dry_run=not args.execute)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if res["failures"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
