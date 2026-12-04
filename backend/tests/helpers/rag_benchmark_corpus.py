"""36 条中文软件测试与研发领域标注检索基准语料（用于离线对比 Keyword / Vector / Hybrid / Hybrid+Rerank）。

声明：本基准在本地受控编码器测试桩上运行，用于量化不同召回策略在精确错误码、中文同义改写、
接口契约路径、多表结构及负样本上的相对指标变化；不能替代真实外部模型服务的线上验收评估。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BenchmarkDoc:
    doc_key: str
    title: str
    category: str
    content: str


@dataclass(frozen=True)
class BenchmarkQuery:
    query_id: str
    bucket: str
    query: str
    relevant_doc_keys: tuple[str, ...]


BENCHMARK_DOCS: tuple[BenchmarkDoc, ...] = (
    BenchmarkDoc("refund_sla", "逆向资金与退款时效规范", "business_doc", "# 逆向资金规则\n\n用户发起退款申请后，系统须在 3 个工作日内完成原路退回。微信支付最长 24 小时退还全额手续费，银联快捷最长 72 小时不退还通道费。"),
    BenchmarkDoc("pay_callback", "支付回调验签与幂等规范", "api_doc", "# 支付回调\n\nPOST /api/v1/payments/callback 必须校验 RSA2 签名并基于商户订单号保持幂等，超时时间 5 秒，失败后按指数退避重试 3 次，错误码 ERR_PAY_409 表示幂等冲突。"),
    BenchmarkDoc("auth_rbac", "租户隔离与越权拦截规范", "test_standard", "# 权限与鉴权\n\n平台采用三层 RBAC 隔离：非组织或非项目成员访问统一返回 HTTP 404（错误码 ERR_AUTH_404）隐藏资源存在性，角色不足返回 HTTP 403（ERR_AUTH_403）。"),
    BenchmarkDoc("jwt_lifecycle", "JWT 令牌与登录锁定策略", "tech_doc", "# 登录安全\n\n访问令牌有效期 24 小时，连续 5 次密码错误将锁定账号 15 分钟，吊销后的 JTI 存入 Redis 黑名单禁止继续访问。"),
    BenchmarkDoc("rate_limit", "网关限流熔断与降级策略", "tech_doc", "# 高可用治理\n\n核心下单接口单实例限流 500 QPS，下游连续超时达到阈值触发熔断并在 30 秒后半开探测，触发限流返回 ERR_GW_429。"),
    BenchmarkDoc("risk_audit", "大额出金风控人工复核规则", "business_doc", "# 风控审核\n\n单笔交易或出金金额超过 50000 元触发规则 RISK_001，冻结出金并要求人工复核与短信二次校验。"),
    BenchmarkDoc("contract_order", "订单创建 OpenAPI 契约", "api_doc", "# POST /api/v1/orders\n\n请求体必填字段 merchant_order_no、amount_cents、currency，响应返回 order_id 与 status=PENDING，错误码 ERR_ORD_422 表示金额非法。"),
    BenchmarkDoc("dead_letter", "异步任务重试与死信队列治理", "tech_doc", "# 队列可靠性\n\n幂等任务租约过期后最多自动重入队 2 次，超过上限进入死信队列并发送告警；非幂等任务严禁盲目重试。"),
    BenchmarkDoc("db_failover", "主库故障切换与只读降级预案", "defect", "# 线上故障复盘\n\n主库宕机时 15 秒内完成备库提升切换，期间写接口返回 ERR_DB_503，只读查询切至只读副本保障可用性。"),
    BenchmarkDoc("gray_release", "核心支付灰度发布与回滚门禁", "test_standard", "# 发布规范\n\n支付与账单服务灰度发布前必须完成冒烟测试、OpenAPI 契约测试与全链路回归测试，错误率超过 0.5% 自动回滚。"),
    BenchmarkDoc("ssrf_guard", "出站 HTTP 防 SSRF 与 DNS Pinning 规范", "tech_doc", "# 出站安全\n\n所有外部 Webhook 与模型调用必须经过 GuardedTransport 一次性 DNS 解析并绑定公网 IP，禁止重定向并拦截 127.0.0.1 与 169.254.169.254。"),
    BenchmarkDoc("secret_redaction", "凭据 Fernet 加密与日志脱敏规范", "test_standard", "# 敏感数据保护\n\nAPI Key 与密码必须使用 Fernet 加密落库，界面仅展示 masked_value，审计日志经 redact_sensitive_data 自动脱敏。"),
)

BENCHMARK_QUERIES: tuple[BenchmarkQuery, ...] = (
    # 1. 精确错误码与规则编码（8 条）
    BenchmarkQuery("Q01", "exact_code", "ERR_PAY_409", ("pay_callback",)),
    BenchmarkQuery("Q02", "exact_code", "ERR_AUTH_403 角色不足", ("auth_rbac",)),
    BenchmarkQuery("Q03", "exact_code", "ERR_AUTH_404 资源存在性", ("auth_rbac",)),
    BenchmarkQuery("Q04", "exact_code", "ERR_GW_429", ("rate_limit",)),
    BenchmarkQuery("Q05", "exact_code", "RISK_001 阈值", ("risk_audit",)),
    BenchmarkQuery("Q06", "exact_code", "ERR_ORD_422", ("contract_order",)),
    BenchmarkQuery("Q07", "exact_code", "ERR_DB_503 主库", ("db_failover",)),
    BenchmarkQuery("Q08", "exact_code", "169.254.169.254 SSRF", ("ssrf_guard",)),
    # 2. 接口路径与字段契约（6 条）
    BenchmarkQuery("Q09", "api_contract", "POST /api/v1/payments/callback RSA2", ("pay_callback",)),
    BenchmarkQuery("Q10", "api_contract", "POST /api/v1/orders merchant_order_no amount_cents", ("contract_order",)),
    BenchmarkQuery("Q11", "api_contract", "GuardedTransport DNS Pinning 重定向", ("ssrf_guard",)),
    BenchmarkQuery("Q12", "api_contract", "Fernet masked_value redact_sensitive_data", ("secret_redaction",)),
    BenchmarkQuery("Q13", "api_contract", "JTI Redis 黑名单", ("jwt_lifecycle",)),
    BenchmarkQuery("Q14", "api_contract", "支付回调 5 秒 指数退避", ("pay_callback",)),
    # 3. 中文同义改写 / 语义召回（8 条）
    BenchmarkQuery("Q15", "semantic_paraphrase", "撤单返款怎么处理", ("refund_sla",)),
    BenchmarkQuery("Q16", "semantic_paraphrase", "买家申请退货钱什么时候回到原账户", ("refund_sla",)),
    BenchmarkQuery("Q17", "semantic_paraphrase", "交易流水重复通知如何防重", ("pay_callback",)),
    BenchmarkQuery("Q18", "semantic_paraphrase", "没有权限访问别的团队项目会报什么错", ("auth_rbac",)),
    BenchmarkQuery("Q19", "semantic_paraphrase", "并发流量太高下游超时怎么办", ("rate_limit",)),
    BenchmarkQuery("Q20", "semantic_paraphrase", "线上事故崩溃数据库主节点挂了如何切换", ("db_failover",)),
    BenchmarkQuery("Q21", "semantic_paraphrase", "登录连续输错密码账号被锁多久", ("jwt_lifecycle",)),
    BenchmarkQuery("Q22", "semantic_paraphrase", "如何防止密钥泄露到审计日志", ("secret_redaction",)),
    # 4. 复合业务场景与多词查询（8 条）
    BenchmarkQuery("Q23", "composite", "微信支付 银联快捷 退款手续费差异", ("refund_sla",)),
    BenchmarkQuery("Q24", "composite", "大额出金超过五万元如何冻结复核", ("risk_audit",)),
    BenchmarkQuery("Q25", "composite", "非幂等任务 Worker 失联后能否自动重试", ("dead_letter",)),
    BenchmarkQuery("Q26", "composite", "灰度发布前必须通过哪些测试门禁", ("gray_release",)),
    BenchmarkQuery("Q27", "composite", "限流熔断半开探测时间", ("rate_limit",)),
    BenchmarkQuery("Q28", "composite", "主备切换期间只读查询如何降级", ("db_failover",)),
    BenchmarkQuery("Q29", "composite", "下单接口金额非法返回什么错误码", ("contract_order",)),
    BenchmarkQuery("Q30", "composite", "死信队列与租约过期重试次数", ("dead_letter",)),
    # 5. 跨文档歧义与多相关文档（4 条）
    BenchmarkQuery("Q31", "ambiguous", "支付 幂等 退款 规范", ("pay_callback", "refund_sla")),
    BenchmarkQuery("Q32", "ambiguous", "鉴权 越权 令牌 安全", ("auth_rbac", "jwt_lifecycle")),
    BenchmarkQuery("Q33", "ambiguous", "重试 熔断 降级 故障", ("rate_limit", "dead_letter", "db_failover")),
    BenchmarkQuery("Q34", "ambiguous", "OpenAPI 契约 订单 灰度", ("contract_order", "gray_release")),
    # 6. 领域边界外负样本（2 条：验证不强行高分误报）
    BenchmarkQuery("Q35", "negative_oos", "公司食堂周三午餐菜单与停车补贴", ()),
    BenchmarkQuery("Q36", "negative_oos", "量子力学薛定谔方程波函数归一化", ()),
)
