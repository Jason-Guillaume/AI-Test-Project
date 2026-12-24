"""飞书机器人安全投递器（支持文本与交互式卡片、HMAC-SHA256 加签、业务码校验、退避重试与防 SSRF）。

飞书机器人属于业务通知能力，不属于外部 CI。
当未配置真实飞书 Webhook、目标被 SSRF 拦截或飞书返回非零业务码时，如实记录状态，严禁伪造成功。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.outbound_http import BlockedDestinationError, build_guarded_client
from app.modules.notifications.sanitizer import sanitize_message_text


@dataclass
class FeishuDeliveryResult:
    status: str  # sent / failed / uncertain / blocked_ssrf / skipped_no_credentials
    http_status: int | None = None
    business_code: int | None = None
    business_message: str = ""
    attempt_count: int = 1
    error_message: str = ""
    payload_preview: str = ""


def build_feishu_signature(timestamp: str, secret: str) -> str:
    """按飞书自定义机器人规范计算 HMAC-SHA256 签名。"""
    string_to_sign = f"{timestamp}\n{secret}".encode()
    digest = hmac.new(string_to_sign, b"", digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def _format_duration(duration_ms: int) -> str:
    sec = max(0.0, duration_ms / 1000.0)
    if sec < 60:
        return f"{sec:.1f} 秒"
    return f"{sec / 60.0:.1f} 分钟"


def _resolve_card_verdict(pipeline_status: str, fail_sum: int, allure_report_status: str) -> tuple[str, str]:
    if pipeline_status in {"cancelled", "timed_out"} or allure_report_status == "failed":
        return "orange", f"执行异常（状态：{pipeline_status}）"
    if pipeline_status == "succeeded" and fail_sum == 0:
        return "green", "测试通过"
    verdict = f"测试未通过（{fail_sum} 条失败/异常）" if fail_sum > 0 else f"流水线失败（{pipeline_status}）"
    return "red", verdict


def _build_card_actions(allure_report_url: str, run_detail_url: str) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    if allure_report_url:
        actions.append(
            {"tag": "button", "text": {"tag": "plain_text", "content": "前往 ALLURE 查看报告明细"}, "type": "primary", "url": allure_report_url}
        )
    if run_detail_url:
        actions.append(
            {"tag": "button", "text": {"tag": "plain_text", "content": "查看执行详情"}, "type": "default", "url": run_detail_url}
        )
    return actions


def build_pipeline_feishu_card(
    *,
    project_name: str,
    pipeline_name: str,
    environment_name: str,
    branch: str,
    commit_sha: str,
    run_id: int,
    trigger_source: str,
    duration_ms: int,
    pipeline_status: str,
    canonical_summary: dict[str, Any],
    allure_report_url: str = "",
    run_detail_url: str = "",
    allure_report_status: str = "",
    allure_report_error: str = "",
    mention_all: bool = False,
) -> dict[str, Any]:
    """构造飞书交互式测试报告卡片（绿=通过、红=测试失败、橙=基础设施异常/报告缺失）。"""
    total = int(canonical_summary.get("total") or 0)
    passed = int(canonical_summary.get("passed") or 0)
    failed = int(canonical_summary.get("failed") or 0)
    broken = int(canonical_summary.get("broken") or 0)
    skipped = int(canonical_summary.get("skipped") or 0)
    unknown = int(canonical_summary.get("unknown") or 0)
    pass_rate_display = str(canonical_summary.get("pass_rate_display") or "N/A")
    retry_count = int(canonical_summary.get("retry_count") or 0)
    template, verdict = _resolve_card_verdict(pipeline_status, failed + broken + unknown, allure_report_status)

    meta_lines = [
        f"项目：**{sanitize_message_text(project_name, max_length=80)}**",
        f"流水线：{sanitize_message_text(pipeline_name, max_length=100)}",
        f"分支：{sanitize_message_text(branch or 'main', max_length=80)}",
    ]
    # 单行只展示一个指标；异常/未知仅在非零时单独成行，避免计数被静默丢弃
    stat_lines = [f"总用例数：**{total}**", f"成功：**{passed}**", f"失败：**{failed}**"]
    if broken > 0:
        stat_lines.append(f"异常：**{broken}**")
    if unknown > 0:
        stat_lines.append(f"未知：**{unknown}**")
    stat_lines.append(f"跳过：**{skipped}**")
    stat_lines.append(f"通过率：**{pass_rate_display}**")
    if retry_count > 0:
        stat_lines.append(f"原始尝试：{canonical_summary.get('raw_attempt_count', total)}（含重试 {retry_count} 次）")
    display_duration_ms = int(canonical_summary.get("test_duration_ms") or 0) or duration_ms
    stat_lines.append(f"执行耗时：{_format_duration(display_duration_ms)}")
    if allure_report_status == "failed":
        stat_lines.append(f"⚠️ 报告生成异常：{sanitize_message_text(allure_report_error or 'Allure 报告生成失败', max_length=180)}")

    elements: list[dict[str, Any]] = [
        {"tag": "div", "text": {"tag": "lark_md", "content": f"**执行结果：{verdict}**"}},
        {"tag": "hr"},
        {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(meta_lines)}},
        {"tag": "hr"},
        {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(stat_lines)}},
    ]
    if mention_all:
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": "<at id=all></at>"}})
    actions = _build_card_actions(allure_report_url, run_detail_url)
    if actions:
        elements.append({"tag": "action", "actions": actions})
    elements.append({"tag": "note", "elements": [{"tag": "lark_md", "content": "Quality Engineering · Continuous Verification"}]})
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True, "enable_forward": True},
            "header": {"template": template, "title": {"tag": "plain_text", "content": "自动化测试报告"}},
            "elements": elements,
        },
    }


def build_defect_share_feishu_card(
    *,
    project_name: str,
    batch_title: str,
    defect_count: int,
    share_url: str,
    expires_at_display: str,
    require_review: bool = True,
) -> dict[str, Any]:
    """构造飞书缺陷协作分享交互式卡片（仅展示所属项目、缺陷数量、有效期与完整分享链接）。"""
    safe_project = sanitize_message_text(project_name or "未命名项目", max_length=80)
    safe_title = sanitize_message_text(batch_title or "缺陷协作分享", max_length=120)
    safe_url = (share_url or "").strip()
    is_http_url = safe_url.startswith("http://") or safe_url.startswith("https://")
    policy_label = "需测试审核后回写" if require_review else "反馈即时受控回写"

    info_lines = [
        f"所属项目：**{safe_project}**",
        f"缺陷数量：**{defect_count} 条**",
        f"分享主题：{safe_title}",
        f"有效期至：{expires_at_display}",
        f"回写策略：{policy_label}",
    ]
    if safe_url:
        info_lines.append(f"访问地址：{safe_url}")

    elements: list[dict[str, Any]] = [
        {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(info_lines)}},
    ]
    if is_http_url:
        elements.append({"tag": "hr"})
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "打开缺陷详情列表"},
                        "type": "primary",
                        "url": safe_url,
                    }
                ],
            }
        )
    elements.append(
        {"tag": "note", "elements": [{"tag": "lark_md", "content": "AI-Test Quality Platform · Controlled Defect Sharing"}]}
    )
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True, "enable_forward": True},
            "header": {
                "template": "blue",
                "title": {"tag": "plain_text", "content": f"缺陷协作分享 · 共 {defect_count} 条"},
            },
            "elements": elements,
        },
    }


def _parse_feishu_business_response(resp: httpx.Response) -> tuple[bool, int | None, str, bool]:
    """校验飞书 JSON 业务返回码。返回 (ok, code, msg, is_uncertain)。"""
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001
        return False, None, "飞书返回非 JSON 响应体，投递结果不确定", True
    if not isinstance(data, dict):
        return False, None, "飞书返回结构异常，投递结果不确定", True
    code = data.get("code")
    if code is None:
        code = data.get("StatusCode")
    msg = str(data.get("msg") or data.get("StatusMessage") or "")
    if code is None:
        return False, None, "飞书响应缺少业务状态码字段，投递结果不确定", True
    try:
        code_int = int(code)
    except (TypeError, ValueError):
        return False, None, f"飞书业务状态码格式异常：{code}", True
    return code_int == 0, code_int, msg[:280], False


def _evaluate_feishu_response(resp: httpx.Response, attempt: int, preview: str) -> tuple[FeishuDeliveryResult, bool]:
    """解析单次 HTTP 响应，返回 (result, should_retry)。"""
    if 200 <= resp.status_code < 300:
        ok, bcode, bmsg, is_uncertain = _parse_feishu_business_response(resp)
        if ok:
            return FeishuDeliveryResult(
                status="sent", http_status=resp.status_code, business_code=bcode,
                business_message=bmsg, attempt_count=attempt, payload_preview=preview,
            ), False
        return FeishuDeliveryResult(
            status="uncertain" if is_uncertain else "failed", http_status=resp.status_code,
            business_code=bcode, business_message=bmsg, attempt_count=attempt,
            error_message=bmsg or f"飞书业务返回错误（code={bcode}）", payload_preview=preview,
        ), False
    res = FeishuDeliveryResult(
        status="failed", http_status=resp.status_code, attempt_count=attempt,
        error_message=f"飞书 Webhook 返回 HTTP {resp.status_code}", payload_preview=preview,
    )
    return res, resp.status_code >= 500


def _post_feishu_payload(
    *,
    webhook_url: str | None,
    payload: dict[str, Any],
    preview: str,
    signing_secret: str | None = None,
    timeout_seconds: float = 8.0,
    max_attempts: int = 3,
    backoff_base_seconds: float = 0.4,
    client_override: httpx.Client | None = None,
) -> FeishuDeliveryResult:
    if not webhook_url or not webhook_url.strip():
        return FeishuDeliveryResult(
            status="skipped_no_credentials", attempt_count=0,
            error_message="未配置真实飞书机器人 Webhook 凭据，跳过远端推送", payload_preview=preview,
        )

    attempts = max(1, min(max_attempts, 5))
    last_res = FeishuDeliveryResult(status="failed", error_message="未执行推送", payload_preview=preview)
    for attempt in range(1, attempts + 1):
        body = dict(payload)
        if signing_secret:
            ts = str(int(time.time()))
            body["timestamp"] = ts
            body["sign"] = build_feishu_signature(ts, signing_secret)
        try:
            if client_override is not None:
                resp = client_override.post(webhook_url.strip(), json=body)
            else:
                with build_guarded_client(timeout=timeout_seconds) as client:
                    resp = client.post(webhook_url.strip(), json=body)
            last_res, should_retry = _evaluate_feishu_response(resp, attempt, preview)
            if not should_retry:
                return last_res
        except BlockedDestinationError as exc:
            return FeishuDeliveryResult(status="blocked_ssrf", attempt_count=attempt, error_message=str(exc), payload_preview=preview)
        except httpx.TimeoutException as exc:
            last_res = FeishuDeliveryResult(status="uncertain", attempt_count=attempt, error_message=f"飞书推送超时（投递状态不确定）：{exc}", payload_preview=preview)
        except Exception as exc:  # noqa: BLE001
            last_res = FeishuDeliveryResult(status="failed", attempt_count=attempt, error_message=f"飞书推送异常：{exc}", payload_preview=preview)
        if attempt < attempts and backoff_base_seconds > 0:
            time.sleep(backoff_base_seconds * (2 ** (attempt - 1)))
    return last_res


def send_feishu_card_message(
    *,
    webhook_url: str | None,
    card_payload: dict[str, Any],
    signing_secret: str | None = None,
    timeout_seconds: float = 8.0,
    max_attempts: int = 3,
    backoff_base_seconds: float = 0.4,
    client_override: httpx.Client | None = None,
) -> FeishuDeliveryResult:
    """发送飞书交互式卡片，校验 HTTP 与业务返回码并支持瞬态退避重试。"""
    title = str(((card_payload.get("card") or {}).get("header") or {}).get("title", {}).get("content") or "自动化测试报告")
    elements = (card_payload.get("card") or {}).get("elements") or []
    first_md = str((elements[0].get("text") or {}).get("content") or "") if elements else ""
    preview = sanitize_message_text(f"[{title}] {first_md}", max_length=300)
    return _post_feishu_payload(
        webhook_url=webhook_url,
        payload=card_payload,
        preview=preview,
        signing_secret=signing_secret,
        timeout_seconds=timeout_seconds,
        max_attempts=max_attempts,
        backoff_base_seconds=backoff_base_seconds,
        client_override=client_override,
    )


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
    payload: dict[str, Any] = {"msg_type": "text", "content": {"text": full_text}}
    return _post_feishu_payload(
        webhook_url=webhook_url,
        payload=payload,
        preview=preview,
        signing_secret=signing_secret,
        timeout_seconds=timeout_seconds,
        max_attempts=1,
    )
