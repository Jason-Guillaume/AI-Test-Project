"""幂等初始化平台管理员脚本（严禁默认弱密码进入生产，不打印密码明文）。"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402
from app.core.database import SessionLocal  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.modules.system.models import User  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="初始化平台管理员账号")
    parser.add_argument("--username", default=os.getenv("ADMIN_USERNAME", "admin"))
    parser.add_argument("--email", default=os.getenv("ADMIN_EMAIL", "admin@example.com"))
    parser.add_argument("--password", default=os.getenv("ADMIN_PASSWORD", ""))
    args = parser.parse_args()

    if len(args.password) < 8:
        print("错误：必须通过 --password 或 ADMIN_PASSWORD 提供不少于 8 位的管理员密码", file=sys.stderr)
        sys.exit(1)

    with SessionLocal() as db:
        existing = db.scalar(select(User).where(User.username == args.username))
        if existing is not None:
            print(f"管理员已存在：{existing.username} (id={existing.id})，跳过重复创建")
            return
        user = User(
            username=args.username,
            email=args.email,
            full_name="平台管理员",
            password_hash=hash_password(args.password),
            is_active=True,
            is_admin=True,
        )
        db.add(user)
        db.commit()
        print(f"管理员初始化完成：{user.username} (id={user.id})")


if __name__ == "__main__":
    main()
