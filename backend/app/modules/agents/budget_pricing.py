"""V3 Decimal 成本计算、价目元数据与 Redis 分布式并发租约辅助模块。"""
from __future__ import annotations

import logging
import time
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from redis import Redis

from app.core.config import settings
from app.core.errors import AppError
from app.modules.agents.models import ModelConfig

logger = logging.getLogger(__name__)
RESERVATION_LEASE_SECONDS = 300
QUANT_USD = Decimal("0.000001")
THOUSAND = Decimal("1000")
ZERO_USD = Decimal("0.000000")

_ACQUIRE_LEASE_LUA = """
redis.call("ZREMRANGEBYSCORE", KEYS[1], "-inf", tonumber(ARGV[1]))
local current = redis.call("ZCARD", KEYS[1])
if current >= tonumber(ARGV[2]) then
    return 0
end
redis.call("ZADD", KEYS[1], tonumber(ARGV[3]), ARGV[4])
redis.call("EXPIRE", KEYS[1], tonumber(ARGV[5]))
return 1
"""


def to_decimal(value: Any) -> Decimal:
    if value is None:
        return ZERO_USD
    try:
        return Decimal(str(value)).quantize(QUANT_USD, rounding=ROUND_HALF_UP)
    except Exception:  # noqa: BLE001
        return ZERO_USD


def compute_estimated_cost_decimal(
    model_cfg: ModelConfig | None,
    *,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
    reasoning_tokens: int = 0,
) -> Decimal:
    """按价目表使用 Decimal 精确计算估算成本（包含输入、输出、缓存与推理单位）。"""
    if model_cfg is None or model_cfg.provider == "test_double":
        return ZERO_USD
    in_price = to_decimal(model_cfg.input_price_per_1k)
    out_price = to_decimal(model_cfg.output_price_per_1k)
    billable_in = max(0, int(input_tokens) - max(0, int(cached_tokens)))
    cached_in = max(0, int(cached_tokens))
    out_total = max(0, int(output_tokens)) + max(0, int(reasoning_tokens))
    cost = (
        (Decimal(billable_in) / THOUSAND) * in_price
        + (Decimal(cached_in) / THOUSAND) * (in_price * Decimal("0.5"))
        + (Decimal(out_total) / THOUSAND) * out_price
    )
    return cost.quantize(QUANT_USD, rounding=ROUND_HALF_UP)


def resolve_pricing_meta(model_cfg: ModelConfig | None) -> tuple[str, str, str]:
    """返回 (pricing_status, pricing_version, pricing_source)。"""
    if model_cfg is None or model_cfg.provider == "test_double":
        return "free", "test_double:v1", "test_double"
    ts = model_cfg.updated_at.isoformat() if getattr(model_cfg, "updated_at", None) else "v1"
    ver = f"model:{model_cfg.id}:{ts}"[:48]
    if to_decimal(model_cfg.input_price_per_1k) > ZERO_USD or to_decimal(model_cfg.output_price_per_1k) > ZERO_USD:
        return "known", ver, "model_config"
    status = str(getattr(model_cfg, "pricing_status", "unknown") or "unknown")
    if status in {"known", "free"}:
        return status, ver, "model_config"
    return "unknown", ver, "unknown"


def resolve_pricing_status(model_cfg: ModelConfig | None) -> str:
    return resolve_pricing_meta(model_cfg)[0]


def acquire_distributed_leases(
    *,
    org_id: int,
    project_id: int,
    provider: str,
    model_name: str,
    lease_token: str,
    ttl_seconds: int = RESERVATION_LEASE_SECONDS,
) -> list[str]:
    checks: list[tuple[str, int, str]] = []
    if settings.SUPERAGENT_ORG_INFLIGHT_LIMIT > 0:
        checks.append((f"atp:sa:inflight:org:{org_id}", settings.SUPERAGENT_ORG_INFLIGHT_LIMIT, "组织级并发上限"))
    if settings.SUPERAGENT_PROJECT_INFLIGHT_LIMIT > 0:
        checks.append((f"atp:sa:inflight:project:{project_id}", settings.SUPERAGENT_PROJECT_INFLIGHT_LIMIT, "项目级并发上限"))
    if settings.SUPERAGENT_PROVIDER_INFLIGHT_LIMIT > 0 and provider:
        checks.append((f"atp:sa:inflight:provider:{provider}", settings.SUPERAGENT_PROVIDER_INFLIGHT_LIMIT, f"供应商 {provider} 并发上限"))
    if settings.SUPERAGENT_MODEL_INFLIGHT_LIMIT > 0 and model_name:
        checks.append((f"atp:sa:inflight:model:{provider}:{model_name}", settings.SUPERAGENT_MODEL_INFLIGHT_LIMIT, f"模型 {model_name} 并发上限"))
    if not checks:
        return []

    acquired: list[str] = []
    now_ts = time.time()
    exp_ts = now_ts + ttl_seconds
    try:
        with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1, socket_timeout=2) as redis:
            for key, limit, label in checks:
                ok = int(redis.eval(_ACQUIRE_LEASE_LUA, 1, key, str(now_ts), str(limit), str(exp_ts), lease_token, str(ttl_seconds + 30)))
                if ok != 1:
                    for held in acquired:
                        redis.zrem(held, lease_token)
                    raise AppError(429, "PROVIDER_CONCURRENCY_EXCEEDED", f"已达到{label}（上限 {limit}），请稍后重试或调整并发配置")
                acquired.append(key)
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001
        if settings.ENVIRONMENT == "production":
            raise AppError(503, "BUDGET_LEASE_UNAVAILABLE", f"分布式并发限流服务暂不可用：{exc}") from exc
        logger.warning("Redis 分布式限流暂不可用（非生产环境降级放行）：%s", exc)
    return acquired


def release_distributed_leases(redis_keys: list[str], lease_token: str) -> None:
    if not redis_keys or not lease_token:
        return
    try:
        with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1, socket_timeout=2) as redis:
            for key in redis_keys:
                redis.zrem(key, lease_token)
    except Exception:  # noqa: BLE001
        logger.warning("释放 Redis 并发租约 %s 失败，将随 TTL 自动过期", lease_token)


def renew_distributed_leases(redis_keys: list[str], lease_token: str, extend_seconds: int) -> None:
    if not redis_keys or not lease_token:
        return
    try:
        exp_ts = time.time() + extend_seconds
        with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1, socket_timeout=2) as redis:
            for key in redis_keys:
                redis.zadd(key, {lease_token: exp_ts}, xx=True)
                redis.expire(key, extend_seconds + 30)
    except Exception:  # noqa: BLE001
        logger.warning("续期 Redis 并发租约 %s 失败", lease_token)
