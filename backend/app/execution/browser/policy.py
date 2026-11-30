"""浏览器请求 URL 校验与请求头透传策略（项目出站白名单已移除）。"""
import ipaddress
import socket
import time
from urllib.parse import urljoin, urlsplit
from app.core.http.errors import bad_request


class TargetPolicy:
    """校验浏览器访问的 HTTP/HTTPS URL 合法性并处理自定义请求头与超时。

    当 targets 为 None（默认）时放行任意合法 HTTP/HTTPS 目标；
    当显式传入 targets 集合（例如隔离单元测试）时仍按显式集合过滤。
    """

    def __init__(self, targets=None):
        """初始化目标策略；targets 为 None 表示不启用项目出站白名单限制。"""
        self.resolver_rules = []
        if targets is None:
            self.targets = None
            return
        self.targets = {(scheme.lower(), host.lower(), port) for scheme, host, port in targets}
        for host in sorted({t[1] for t in self.targets}):
            try:
                addresses = {i[4][0] for i in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
            except socket.gaierror as exc:
                raise bad_request("目标 DNS 解析失败") from exc
            safe = [a for a in addresses if not self._forbidden_address(a)]
            if not safe:
                raise bad_request("目标解析到禁止的链路本地或未指定地址")
            address = sorted(safe)[0]
            self.resolver_rules.append(f"MAP {host} {address}")

    @staticmethod
    def _forbidden_address(address):
        """拒绝链路本地、组播和未指定地址。"""
        ip = ipaddress.ip_address(address)
        return ip.is_link_local or ip.is_multicast or ip.is_unspecified

    def allows(self, url):
        """拒绝内嵌凭据 URL、非法端口与非 HTTP(S) 协议。"""
        try:
            parsed = urlsplit(url)
            if not (
                parsed.scheme in ("http", "https")
                and parsed.hostname
                and not parsed.username
                and not parsed.password
            ):
                return False
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if self.targets is None:
                return True
            return (parsed.scheme, parsed.hostname.lower(), port) in self.targets
        except (ValueError, AttributeError):
            return False

    def require(self, url):
        """非法 URL 在网络 IO 前失败；异常不包含带凭据的完整 URL。"""
        if not self.allows(url):
            raise bad_request("页面或资源目标地址不合法")
        return url

    def route(self, route):
        """拦截全部请求，并在交给浏览器前检查重定向目标。"""
        if not self.allows(route.request.url):
            route.abort("blockedbyclient")
            return
        try:
            # 不让网络层自动跟随跳转，否则首次 URL 的授权会被重定向绕过。
            headers = dict(route.request.headers)
            source, target = urlsplit(getattr(self, "header_origin", "")), urlsplit(route.request.url)
            if (source.scheme, source.netloc) == (target.scheme, target.netloc):
                headers.update(getattr(self, "request_headers", {}))
            remaining = int((getattr(self, "deadline", time.monotonic() + 15) - time.monotonic()) * 1000)
            if remaining <= 0:
                route.abort("timedout")
                return
            response = route.fetch(max_redirects=0, timeout=min(15000, remaining), headers=headers)
            location = response.headers.get("location")
            if 300 <= response.status < 400 and location and not self.allows(urljoin(route.request.url, location)):
                route.abort("blockedbyclient")
            else:
                route.fulfill(response=response)
        except Exception:
            route.abort("failed")
