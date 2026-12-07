"""敏感凭据与执行快照 Fernet 认证加密、密钥轮换与服务端密钥摘要工具。

源码复用自 jamofer/testjam (commit c23f6767, MIT) services/integration_crypto.py 模式，
扩展支持 MultiFernet 密钥轮换、结构化 JSON 认证加密及基于服务端密钥的 HMAC-SHA256 摘要，
杜绝低熵敏感值哈希暴露与密文密钥不可用时的静默明文回退。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import settings


class CryptoKeyError(ValueError):
    """加密密钥缺失、格式非法或无法解密时抛出的显式安全异常。"""


def _parse_fernet(raw_key: str, *, label: str) -> Fernet:
    try:
        return Fernet(raw_key.strip().encode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise CryptoKeyError(f"加密密钥配置非法（{label}）：{exc}") from exc


def _derive_dev_key() -> bytes:
    if not settings.SECRET_KEY or len(settings.SECRET_KEY) < 16:
        raise CryptoKeyError("未配置可用的加密密钥，拒绝降级明文存储")
    digest = hashlib.sha256(settings.SECRET_KEY.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _resolve_primary_key_bytes() -> bytes:
    raw = (settings.ENCRYPTION_KEY or "").strip()
    if raw:
        _parse_fernet(raw, label="ENCRYPTION_KEY")
        return raw.encode("utf-8")
    if settings.ENVIRONMENT == "production":
        raise CryptoKeyError("生产环境未配置 ENCRYPTION_KEY，拒绝加解密操作")
    return _derive_dev_key()


def _get_multi_fernet() -> MultiFernet:
    """构造支持主密钥加密、历史密钥平滑解密的 MultiFernet 实例。"""
    primary = Fernet(_resolve_primary_key_bytes())
    fernets: list[Fernet] = [primary]
    prev_raw = (settings.ENCRYPTION_PREVIOUS_KEYS or "").strip()
    if prev_raw:
        for idx, item in enumerate(prev_raw.split(","), start=1):
            candidate = item.strip()
            if candidate:
                fernets.append(_parse_fernet(candidate, label=f"ENCRYPTION_PREVIOUS_KEYS[{idx}]"))
    return MultiFernet(fernets)


def current_key_id() -> str:
    """返回当前生效的主加密密钥逻辑标识。"""
    return (settings.ENCRYPTION_KEY_ID or "primary").strip() or "primary"


def encrypt_secret(plain_text: str) -> str:
    """将明文凭据加密为 Fernet 认证密文字符串。"""
    return _get_multi_fernet().encrypt(plain_text.encode("utf-8")).decode("utf-8")


def decrypt_secret(cipher_text: str) -> str:
    """解密 Fernet/MultiFernet 密文；密钥不可用或密文损坏时抛出 CryptoKeyError。"""
    if not cipher_text or not isinstance(cipher_text, str):
        raise CryptoKeyError("密文为空或格式无效，无法解密")
    try:
        return _get_multi_fernet().decrypt(cipher_text.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise CryptoKeyError("凭据或快照解密失败，请检查 ENCRYPTION_KEY / 轮换密钥配置") from exc


def rotate_ciphertext(cipher_text: str) -> tuple[str, str]:
    """使用当前主密钥重加密历史密文，返回 (key_id, new_ciphertext)。"""
    try:
        rotated = _get_multi_fernet().rotate(cipher_text.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise CryptoKeyError("密文轮换失败：无法用现有主/历史密钥验证原密文") from exc
    return current_key_id(), rotated


def encrypt_payload(payload: dict[str, Any]) -> tuple[str, str]:
    """将结构化执行载荷序列化并执行认证加密，返回 (key_id, ciphertext)。"""
    try:
        serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise CryptoKeyError(f"执行快照序列化失败，无法加密：{exc}") from exc
    return current_key_id(), encrypt_secret(serialized)


def decrypt_payload(cipher_text: str) -> dict[str, Any]:
    """解密并反序列化结构化执行载荷，格式不合法时抛出 CryptoKeyError。"""
    raw = decrypt_secret(cipher_text)
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise CryptoKeyError(f"执行快照反序列化失败：{exc}") from exc
    if not isinstance(data, dict):
        raise CryptoKeyError("执行快照顶层结构非法")
    return data


def compute_keyed_digest(payload: Any, *, purpose: str) -> str:
    """使用服务端派生密钥计算结构化数据的 HMAC-SHA256 摘要，避免低熵敏感值离线穷举。"""
    key_material = _resolve_primary_key_bytes()
    subkey = hmac.new(key_material, f"atp-v2-digest:{purpose}".encode(), hashlib.sha256).digest()
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hmac.new(subkey, raw.encode("utf-8"), hashlib.sha256).hexdigest()


def mask_secret(plain_text: str) -> str:
    """生成不可逆脱敏摘要，用于前端列表与详情展示。"""
    if not plain_text:
        return "****"
    if len(plain_text) <= 6:
        return "******"
    return f"{plain_text[:2]}****{plain_text[-2:]}"
