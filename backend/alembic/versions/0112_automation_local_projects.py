"""允许自动化项目独立于 Jenkins 创建，保留原流水线和历史。"""

import sqlalchemy as sa
from alembic import op

revision = "0112"
down_revision = "0111"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """允许只运行本地脚本的项目不绑定流水线。"""
    op.alter_column("automation_project", "integration_config_id", nullable=True)


def downgrade() -> None:
    """仅在不存在纯本地项目时恢复流水线绑定约束。"""
    exists = op.get_bind().execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM automation_project WHERE integration_config_id IS NULL)"
    )).scalar_one()
    if exists:
        raise RuntimeError("存在未绑定流水线的自动化项目，无法安全降级")
    op.alter_column("automation_project", "integration_config_id", nullable=False)
