"""授权范围内的 OWASP ZAP 本地引擎 HTTP REST 适配器。

安全约束：
- 仅允许连接本地/受控内网部署的 ZAP 实例（不作为外部 CI 平台）；
- 主动扫描仅在 guard.allow_mutating_requests=True 时允许触发；
- 支持轮询期间响应真实取消信号并调用 ZAP stop 接口中止扫描；
- 当本地 ZAP 未部署或不可达时明确抛出连接/状态异常，绝不伪造成功；
- 所有告警证据入库前统一脱敏。
"""
from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlparse

import httpx

from app.core.errors import AppError
from app.modules.security_testing.guardrails import (
    ScanExecutionGuard,
    ScanFindingCandidate,
    SecurityScanCancelledError,
    redact_sensitive_text,
)

_ZAP_RISK_MAP = {
    "3": "high",
    "2": "medium",
    "1": "low",
    "0": "info",
    "high": "high",
    "medium": "medium",
    "low": "low",
    "informational": "info",
}


def validate_local_zap_url(zap_api_url: str) -> str:
    """校验 ZAP API 地址为受控本地或内网地址，防止误连不受信任的公网服务。"""
    clean = (zap_api_url or "").strip().rstrip("/")
    parsed = urlparse(clean)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise AppError(400, "INVALID_ZAP_URL", "OWASP ZAP API 地址格式无效")
    host = parsed.hostname.lower()
    if host not in {"localhost", "127.0.0.1", "zap", "zaproxy", "host.docker.internal"}:
        try:
            ip = ipaddress.ip_address(host)
            if not (ip.is_loopback or ip.is_private):
                raise AppError(403, "ZAP_HOST_NOT_LOCAL", "OWASP ZAP 仅允许连接本地或受控私有网络部署实例")
        except ValueError as exc:
            raise AppError(403, "ZAP_HOST_NOT_LOCAL", "OWASP ZAP 仅允许连接本地或受控私有网络部署实例") from exc
    return clean


def _map_alerts_to_findings(alerts: list[dict[str, Any]], target_url: str) -> list[ScanFindingCandidate]:
    """将 ZAP 告警列表映射为统一脱敏安全发现对象。"""
    findings: list[ScanFindingCandidate] = []
    for alert in alerts:
        risk_raw = str(alert.get("riskcode") or alert.get("risk") or "info").lower()
        cwe_num = str(alert.get("cweid") or "").strip()
        cwe_id = f"CWE-{cwe_num}" if cwe_num and cwe_num != "-1" else ""
        evidence_raw = alert.get("evidence") or alert.get("description") or ""
        findings.append(
            ScanFindingCandidate(
                rule_id=f"zap-{alert.get('pluginId', 'alert')}",
                title=str(alert.get("alert") or alert.get("name") or "ZAP 安全告警")[:255],
                risk_level=_ZAP_RISK_MAP.get(risk_raw, "info"),
                cwe_id=cwe_id,
                url=str(alert.get("url") or target_url)[:1000],
                evidence=redact_sensitive_text(str(evidence_raw), 600),
                remediation=redact_sensitive_text(str(alert.get("solution") or "参考 OWASP ZAP 建议进行修复"), 600),
                engine="owasp-zap",
            )
        )
    return findings


class OwaspZapAdapter:
    """OWASP ZAP REST JSON API 客户端封装。"""

    def __init__(self, zap_api_url: str, api_key: str = "") -> None:
        self.base_url = validate_local_zap_url(zap_api_url)
        self.api_key = api_key

    def _params(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        params = dict(extra or {})
        if self.api_key:
            params["apikey"] = self.api_key
        return params

    def check_health(self, timeout: float = 5.0) -> dict[str, Any]:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            resp = client.get(f"{self.base_url}/JSON/core/view/version/", params=self._params())
            resp.raise_for_status()
            data = resp.json()
            return {"reachable": True, "version": data.get("version", "unknown")}

    def _poll_scan_progress(
        self,
        client: httpx.Client,
        *,
        endpoint: str,
        params: dict[str, Any],
        field: str,
        done_when_lte_zero: bool,
        interval: float,
        cancel_msg: str,
        guard: ScanExecutionGuard,
    ) -> None:
        while True:
            guard.check_alive()
            data = client.get(f"{self.base_url}{endpoint}", params=self._params(params)).json()
            value = int(data.get(field, 0 if done_when_lte_zero else 100))
            if (value <= 0) if done_when_lte_zero else (value >= 100):
                return
            if guard.cancel_event.wait(timeout=interval):
                raise SecurityScanCancelledError(cancel_msg)

    def _stop_zap_jobs(self, client: httpx.Client, spider_id: str | None, ascan_id: str | None) -> None:
        """取消或超时时主动通知 ZAP 停止对应扫描作业。"""
        for endpoint, job_id in (
            ("/JSON/spider/action/stop/", spider_id),
            ("/JSON/ascan/action/stop/", ascan_id),
        ):
            if job_id is None:
                continue
            try:
                client.get(f"{self.base_url}{endpoint}", params=self._params({"scanId": job_id}))
            except Exception:  # noqa: BLE001
                pass

    def run_controlled_scan(
        self,
        *,
        target_url: str,
        scan_mode: str,
        guard: ScanExecutionGuard,
        max_spider_children: int = 10,
    ) -> list[ScanFindingCandidate]:
        """在授权边界与超时/取消控制下执行 ZAP Spider + 被动扫描（及经审批的主动扫描）。"""
        guard.check_alive()
        spider_id: str | None = None
        ascan_id: str | None = None

        with httpx.Client(timeout=15.0, trust_env=False) as client:
            spider_resp = client.get(
                f"{self.base_url}/JSON/spider/action/scan/",
                params=self._params({"url": target_url, "maxChildren": str(max_spider_children), "recurse": "true"}),
            )
            spider_resp.raise_for_status()
            spider_id = str(spider_resp.json().get("scan", "0"))

            try:
                self._poll_scan_progress(
                    client,
                    endpoint="/JSON/spider/view/status/",
                    params={"scanId": spider_id},
                    field="status",
                    done_when_lte_zero=False,
                    interval=0.5,
                    cancel_msg="ZAP Spider 扫描被人工取消",
                    guard=guard,
                )
                self._poll_scan_progress(
                    client,
                    endpoint="/JSON/pscan/view/recordsToScan/",
                    params={},
                    field="recordsToScan",
                    done_when_lte_zero=True,
                    interval=0.5,
                    cancel_msg="ZAP 被动扫描被人工取消",
                    guard=guard,
                )
                if scan_mode == "active" and guard.allow_mutating_requests:
                    ascan_resp = client.get(
                        f"{self.base_url}/JSON/ascan/action/scan/",
                        params=self._params({"url": target_url, "recurse": "true", "inScopeOnly": "false"}),
                    )
                    ascan_resp.raise_for_status()
                    ascan_id = str(ascan_resp.json().get("scan", "0"))
                    self._poll_scan_progress(
                        client,
                        endpoint="/JSON/ascan/view/status/",
                        params={"scanId": ascan_id},
                        field="status",
                        done_when_lte_zero=False,
                        interval=1.0,
                        cancel_msg="ZAP 主动扫描被人工取消",
                        guard=guard,
                    )
            except Exception:
                self._stop_zap_jobs(client, spider_id, ascan_id)
                raise

            alerts_resp = client.get(
                f"{self.base_url}/JSON/core/view/alerts/",
                params=self._params({"baseurl": target_url, "start": "0", "count": "200"}),
            )
            alerts_resp.raise_for_status()
            alerts = alerts_resp.json().get("alerts", [])

        return _map_alerts_to_findings(alerts, target_url)
