"""Allure 公开分享正向授权 Redis 缓存与跨进程即时失效模块。

安全约束：
- 仅缓存 sha256(share_token) + version_id 哈希键对应的目录与过期元数据，绝不缓存明文令牌或文件内容；
- TTL 严格受剩余过期时间与上限（60s）双约束；
- 分享撤销、报告软删/恢复/清除、版本清理时立即跨进程失效全部关联缓存键；
- Redis 不可用时自动静默回退 PostgreSQL 关联查询，绝不绕过鉴权。
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass

import redis

from app.core.config import settings

logger = logging.getLogger(__name__)

_redis_client: redis.Redis | None = None


@dataclass(frozen=True, slots=True)
class AllureAuthGrant:
    """单次 Allure 静态资产访问授权凭证。"""

    version_id: int
    project_id: int
    report_id: int | None
    extracted_rel_dir: str
    entry_file: str
    expires_at_epoch: float | None = None


def _get_redis_client() -> redis.Redis | None:
    global _redis_client
    if not settings.REDIS_URL:
        return None
    if _redis_client is None:
        _redis_client = redis.Redis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=0.35,
            socket_timeout=0.35,
        )
    return _redis_client


def auth_cache_key(share_token: str, version_id: int) -> str:
    """使用不可逆 SHA-256 构造缓存键，避免明文分享令牌落入 Redis 键空间。"""
    digest = hashlib.sha256(share_token.encode("utf-8")).hexdigest()
    return f"atp:allure:pubauth:{digest}:{version_id}"


def read_cached_public_grant(share_token: str, version_id: int) -> AllureAuthGrant | None:
    """读取受控 Redis 授权缓存并强制二次校验过期时间与版本绑定，异常静默回退 DB。"""
    if not settings.ALLURE_AUTH_CACHE_ENABLED:
        return None
    client = _get_redis_client()
    if client is None:
        return None
    try:
        raw = client.get(auth_cache_key(share_token, version_id))
        if not raw:
            return None
        data = json.loads(raw)
        expires_epoch = float(data["expires_at_epoch"])
        if expires_epoch <= time.time() or int(data["version_id"]) != version_id:
            return None
        return AllureAuthGrant(
            version_id=int(data["version_id"]),
            project_id=int(data["project_id"]),
            report_id=int(data["report_id"]) if data.get("report_id") is not None else None,
            extracted_rel_dir=str(data["extracted_rel_dir"]),
            entry_file=str(data["entry_file"]),
            expires_at_epoch=expires_epoch,
        )
    except Exception:  # noqa: BLE001
        return None


def write_cached_public_grant(
    share_token: str,
    grant: AllureAuthGrant,
    *,
    share_id: int,
) -> None:
    """写入受限 TTL 授权缓存并建立 share/report/version 失效索引集合。"""
    if not settings.ALLURE_AUTH_CACHE_ENABLED or grant.expires_at_epoch is None:
        return
    remaining = int(grant.expires_at_epoch - time.time())
    if remaining <= 0:
        return
    ttl = min(max(5, int(settings.ALLURE_AUTH_CACHE_TTL_SECONDS)), 60, remaining)
    client = _get_redis_client()
    if client is None:
        return
    key = auth_cache_key(share_token, grant.version_id)
    payload = json.dumps(
        {
            "version_id": grant.version_id,
            "project_id": grant.project_id,
            "report_id": grant.report_id,
            "extracted_rel_dir": grant.extracted_rel_dir,
            "entry_file": grant.entry_file,
            "expires_at_epoch": grant.expires_at_epoch,
        },
        separators=(",", ":"),
    )
    idx_ttl = max(ttl + 30, 90)
    try:
        pipe = client.pipeline(transaction=False)
        pipe.setex(key, ttl, payload)
        pipe.sadd(f"atp:allure:idx:share:{share_id}", key)
        pipe.expire(f"atp:allure:idx:share:{share_id}", idx_ttl)
        if grant.report_id is not None:
            pipe.sadd(f"atp:allure:idx:report:{grant.report_id}", key)
            pipe.expire(f"atp:allure:idx:report:{grant.report_id}", idx_ttl)
        pipe.sadd(f"atp:allure:idx:version:{grant.version_id}", key)
        pipe.expire(f"atp:allure:idx:version:{grant.version_id}", idx_ttl)
        pipe.execute()
    except Exception:  # noqa: BLE001
        return


def invalidate_allure_auth_cache(
    *,
    share_id: int | None = None,
    report_id: int | None = None,
    version_id: int | None = None,
) -> None:
    """在分享撤销、报告软删/恢复或版本清理时跨进程即时失效全部关联授权缓存。"""
    client = _get_redis_client()
    if client is None:
        return
    idx_keys: list[str] = []
    if share_id is not None:
        idx_keys.append(f"atp:allure:idx:share:{share_id}")
    if report_id is not None:
        idx_keys.append(f"atp:allure:idx:report:{report_id}")
    if version_id is not None:
        idx_keys.append(f"atp:allure:idx:version:{version_id}")
    if not idx_keys:
        return
    try:
        auth_keys: set[str] = set()
        for ik in idx_keys:
            members = client.smembers(ik)
            if members:
                auth_keys.update(members)
        to_delete = [*auth_keys, *idx_keys]
        if to_delete:
            client.delete(*to_delete)
    except Exception:  # noqa: BLE001
        logger.debug("Redis 不可用，已跳过 Allure 授权缓存失效清理")
