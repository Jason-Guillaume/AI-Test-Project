"""使用随机合成凭据核验生产部署契约，禁止打印渲染后的环境变量。"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

from cryptography.fernet import Fernet
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import Settings

_COMPOSE_VAR_RE = re.compile(r"\$\{(V2_[A-Z0-9_]+)")
_ENV_KEY_RE = re.compile(r"^(V2_[A-Z0-9_]+)=", re.MULTILINE)


def _derive_fernet(secret: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest()).decode("ascii")


def render(env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "docker", "compose", "--env-file", os.devnull,
            "-f", "deploy/compose.production.yml", "config", "--format", "json",
        ],
        cwd=ROOT,
        env={**{k: v for k, v in os.environ.items() if not k.startswith("V2_")}, **env},
        capture_output=True,
        check=False,
        timeout=15,
    )


def verify_env_templates() -> None:
    """确认开发与生产 env 模板完整覆盖对应 Compose 文件引用的全部 V2_* 变量。"""
    pairs = (
        ("deploy/compose.production.yml", "deploy/env/production.env.example"),
        ("docker-compose.v2.yml", "deploy/env/development.env.example"),
    )
    for compose_rel, env_rel in pairs:
        referenced = set(_COMPOSE_VAR_RE.findall((ROOT / compose_rel).read_text(encoding="utf-8")))
        defined = set(_ENV_KEY_RE.findall((ROOT / env_rel).read_text(encoding="utf-8")))
        missing = sorted(referenced - defined)
        if missing:
            raise AssertionError(f"{env_rel} 缺少 {compose_rel} 引用的变量: {missing}")


def _assert_invalid_configs_rejected(config: dict[str, str], redis_password: str) -> None:
    dev_derived = _derive_fernet("dev-only-insecure-secret-key-change-me-32chars")
    secret_derived = _derive_fernet(config["SECRET_KEY"])
    primary_enc = config["ENCRYPTION_KEY"]
    cases = (
        ("SECRET_KEY", "v2-compose-dev-secret-key-at-least-32-chars"),
        ("SECRET_KEY", "dev-only-insecure-secret-key-change-me-32chars"),
        ("SECRET_KEY", "test-v2-secret-key-at-least-32-characters-long"),
        ("ENCRYPTION_KEY", ""),
        ("ENCRYPTION_KEY", dev_derived),
        ("ENCRYPTION_KEY", secret_derived),
        ("ENCRYPTION_KEY_ID", "   "),
        ("ENCRYPTION_KEY_ID", "bad/id"),
        ("ENCRYPTION_PREVIOUS_KEYS", "invalid"),
        ("ENCRYPTION_PREVIOUS_KEYS", "非ASCII非法轮换密钥"),
        ("ENCRYPTION_PREVIOUS_KEYS", primary_enc),
        ("ENCRYPTION_PREVIOUS_KEYS", dev_derived),
        ("PUBLIC_APP_BASE_URL", ""),
        ("CORS_ORIGINS", "*"),
        ("ENVIRONMENT", "prod"),
        ("DATABASE_URL", "postgresql://atp_v2:atp_v2_dev_pass@postgres:5432/testplatform_v2"),
        ("REDIS_URL", "redis://redis:6379/0"),
    )
    for key, value in cases:
        try:
            Settings(_env_file=None, **{**config, key: value})
        except ValidationError as exc:
            assert redis_password not in str(exc)
        else:
            raise AssertionError(f"配置校验未拒绝无效字段 {key}")


def verify(profile: dict[str, str], expected: int) -> None:
    result = render(profile)
    if result.returncode:
        raise RuntimeError("生产配置渲染失败")
    services = json.loads(result.stdout)["services"]
    assert [name for name, service in services.items() if service.get("ports")] == ["frontend"]
    frontend = services["frontend"]
    assert frontend["ports"][0]["host_ip"] == "127.0.0.1"
    assert frontend.get("healthcheck"), "frontend 缺少 healthcheck"
    assert frontend.get("mem_limit") and frontend.get("cpus"), "frontend 缺少资源预算"
    assert services["agent-worker"]["deploy"]["replicas"] == expected
    assert "backend" not in (services["backend"].get("depends_on") or {})
    assert "backend" not in (services["migrate"].get("depends_on") or {})
    for name in ("redis", "postgres"):
        assert set(services[name]["networks"]) == {"data"}
    config = services["backend"]["environment"]
    Settings(_env_file=None, **config)
    for name in ("rq-worker", "agent-worker", "background-worker", "scheduler", "migrate"):
        service = services[name]
        assert "container_name" not in service
        assert all(service["environment"][key] == value for key, value in config.items())
    _assert_invalid_configs_rejected(config, profile["V2_REDIS_PASSWORD"])


if __name__ == "__main__":
    fixture = {
        "V2_API_IMAGE": "fixture-api:1",
        "V2_WORKER_IMAGE": "fixture-worker:1",
        "V2_FRONTEND_IMAGE": "fixture-web:1",
        "V2_POSTGRES_PASSWORD": secrets.token_hex(24),
        "V2_REDIS_PASSWORD": secrets.token_hex(24),
        "V2_SECRET_KEY": secrets.token_urlsafe(48),
        "V2_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "V2_ENCRYPTION_PREVIOUS_KEYS": Fernet.generate_key().decode(),
        "V2_PUBLIC_APP_BASE_URL": "https://app.example.test",
        "V2_CORS_ORIGINS": "https://app.example.test",
    }
    verify_env_templates()
    assert render({}).returncode != 0
    verify(fixture, 1)
    verify({**fixture, "V2_AGENT_CONSUMERS": "2", "V2_EXECUTION_MAX_WORKERS": "4"}, 2)
    print("生产部署契约已通过模板一致性、两种容量配置及缺失配置、无效凭据、网络边界检查")
