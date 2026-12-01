"""飞书机器人安全投递器（支持 HMAC-SHA256 加签与防 SSRF GuardedClient）。

飞书机器人属于业务通知能力，不属于外部 CI。
当未配置真实飞书 Webhook 或目标被安全策略拦截时，如实记录状态，严禁伪造成功。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import time
from dataclasses import dataclass

from app.core.outbound_http import BlockedDestinationError, build_guarded_client
from app.modules.notifications.sanitizer import sanitize_message_text


@dataclass
class FeishuDeliveryResult:
    status: str  # sent / failed / blocked_ssrf / skipped_no_credentials
    http_status: int | None = None
    error_message: str = ""
    payload_preview: str = ""


def build_feishu_signature(timestamp: str, secret: str) -> str:
    """按飞书自定义机器人规范计算 HMAC-SHA256 签名。"""
    string_to_sign = f"{timestamp}\n{secret}".encode("utf-8")
    digest = hmac.new(string_to_sign, b"", digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def send_feishu_text_message(
    *,
    webhook_url: str | None,
    title: str,
    content: str,
    signing_secret: str | None = None,
    timeout_seconds: float = 8.0,
) -> FeishuDeliveryResult:
    """向飞书群机器人推送脱敏文本消息，严禁抛异常阻断主业务。"""
    safe_title = sanitize_message_text(title, max_length=200)
    safe_content = sanitize_message_text(content, max_length=1500)
    full_text = f"[{safe_title}]\n{safe_content}" if safe_content else safe_title
    preview = full_text[:300]

    if not webhook_url or not webhook_url.strip():
        return FeishuDeliveryResult(
            status="skipped_no_credentials",
            error_message="未配置真实飞书机器人 Webhook 凭据，跳过远端推送",
            payload_preview=preview,
        )

    payload: dict[str, object] = {
        "msg_type": "text",
        "content": {"text": full_text},
    }
    if signing_secret:
        ts = str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = build_feishu_signature(ts, signing_secret)

    try:
        with build_guarded_client(timeout=timeout_seconds) as client:
            resp = client.post(webhook_url.strip(), json=payload)
            if resp.status_code < 400:
                return FeishuDeliveryResult(
                    status="sent",
                    http_status=resp.status_code,
                    payload_preview=preview,
                )
            return FeishuDeliveryResult(
                status="failed",
                http_status=resp.status_code,
                error_message=f"飞书 Webhook 返回 HTTP {resp.status_code}",
                payload_preview=preview,
            )
    except BlockedDestinationError as exc:
        return FeishuDeliveryResult(
            status="blocked_ssrf",
            error_message=str(exc),
            payload_preview=preview,
        )
    except Exception as exc:  # noqa: BLE001
        return FeishuDeliveryResult(
            status="failed",
            error_message=f"飞书推送异常：{exc}",
            payload_preview=preview,
        )
