"""Web 浏览器目标策略适配；项目出站白名单已移除，返回无白名单限制的目标策略。"""

from app.execution.browser.policy import TargetPolicy


def build_target_policy(db, project_id):
    """构造本次浏览器执行使用的目标策略（不再查询项目出站白名单）。"""
    _ = (db, project_id)
    return TargetPolicy()
