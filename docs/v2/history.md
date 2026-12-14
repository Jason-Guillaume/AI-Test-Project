# V2 历史记录索引

[返回当前工程入口](current.md)。以下材料按原路径归档，保留当时的提交、截图、测试环境和决策。文中的预估、部署命令、通过数与放行结论只适用于原版本。复核某次决策时，可用 `git log --follow -- <文档路径>` 定位提交，再查看该提交中的关联材料。

| 主题 | 历史材料 |
| --- | --- |
| 旧系统与选型 | [旧系统审计](00-legacy-audit.md)、[开源研究](01-open-source-research.md)、[早期迁移矩阵](02-source-migration-matrix.md)、[验证记录](07-poc-results.md) |
| 初始设计 | [架构](03-architecture.md)、[数据库](04-database-design.md)、[接口](05-api-contract.md)、[开发标准](06-development-standards.md)、[架构冻结](architecture-freeze.md) |
| 分期交付 | [P0–P1](08-phase-p0-p1-delivery.md)、[P2–P3](09-phase-p2-p3-delivery.md)、[P4–P5](10-phase-p4-p5-delivery.md)、[平台底座](platform-foundation-delivery-report.md) |
| 运维与验收 | [原部署指南](deployment-guide.md)、[流水线交接](ci-delivery/deployment-runbook.md)、[安全报告](security-report.md)、[发布修复](release-remediation/release-decision.md)、[运行事件](real-time-operational-excellence/release-decision.md) |
| 业务流程 | [业务闭环](business-workflow-closure/release-decision.md)、[历史限制](business-workflow-closure/known-issues.md)、[执行一致性](execution-integrity/release-decision.md)、[知识检索](rag-ecosystem/release-decision.md) |
| 前端与报告 | [可用性](platform-usability/release-decision.md)、[界面截图](platform-usability/screenshots/)、[报告性能](report-performance/release-decision.md)、[基线数据](report-performance/metrics/) |
| Agent | [早期交付](superagent/final-delivery.md)、[发布加固](superagent/release-hardening/release-decision.md)、[会话连续性](agent-continuity-remediation/release-decision.md)、[回归记录](agent-continuity-remediation/test-results.md)、[截图](agent-continuity-remediation/screenshots/) |
