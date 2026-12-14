# Knowledge Center 目标服务器独立授权验收清单（KC12 / 13.2）

> **当前整体状态**：`PENDING / NOT RUN`（待获取目标服务器独立变更授权窗口后逐项执行）  
> **安全红线**：未经单独书面授权，严禁在开发/测试阶段连接目标生产或预发服务器，严禁向真实外部 LLM 提供商发送真实项目文档数据。

---

## 1. 验证边界区分：本地受控夹具 vs 目标服务器实测

| 维度 | 受控本地夹具验证（开发与门禁阶段） | 目标服务器独立授权验收（本清单范围） |
|---|---|---|
| **数据库** | 隔离本地测试库 `testplatform_v2_test` | 目标服务器独立预发/验收库（先备份后升级） |
| **模型调用** | 本地确定性测试替身 / Fake Chat Adapter（零外网） | 已授权的真实 `chat` 模型提供商（仅限脱敏/演练文档） |
| **队列与进程** | 本地单进程或受控子进程夹具 | 目标宿主机真实跨进程 Redis + 多队列 RQ Worker |
| **并发负载** | 本地基准脚本模拟 300+ 文档读写 | 真实 Agent（`atp_agent`）、流水线（`atp_pipeline`）与知识后台（`atp_background`）并行运行 |
| **验收状态** | 随 Track E 各波次自动化测试记录实际结果 | **当前全部为 `PENDING / NOT RUN`** |

---

## 2. 独立授权与安全前提（Pre-Flight Gate）

| 编号 | 检查项 | 验收标准 | 状态 | 执行人 / 记录 |
|---|---|---|---|---|
| SA-01 | 变更授权单与维护窗口确认 | 已获运维/安全负责人书面授权，明确目标主机、时间窗与回滚联系人 | `PENDING / NOT RUN` | 待填写 |
| SA-02 | 测试数据集脱敏核查 | 仅使用脱敏后的演练项目与非敏感样本文档，确认不含真实生产密钥/客户隐私 | `PENDING / NOT RUN` | 待填写 |
| SA-03 | 模型 API Key 隔离与脱敏审计 | 确认日志、错误栈、`usage_json` 与审计表中绝不出现明文 API Key | `PENDING / NOT RUN` | 待填写 |
| SA-04 | 自动摘要默认关闭复核 | 升级后查询 `knowledge_bases` 确认所有存量知识库 `auto_summarize=false`、`summary_model_id IS NULL` | `PENDING / NOT RUN` | 待填写 |

---

## 3. 真实模型提供商与摘要运行时核验

| 编号 | 检查项 | 验收标准 | 状态 | 执行人 / 记录 |
|---|---|---|---|---|
| SA-05 | Chat 模型绑定与类型强校验 | 绑定真实 `chat` 模型成功；尝试将 `embedding`/`rerank` 模型绑定为摘要模型被 400 拒绝 | `PENDING / NOT RUN` | 待填写 |
| SA-06 | 结构化摘要生成与证据锚点校验 | 真实模型返回符合 JSON Schema 的结构化摘要，且全部证据锚点通过 `excerpt_hash` 与 `unicode_codepoint_v1` 校验 | `PENDING / NOT RUN` | 待填写 |
| SA-07 | 真实 Token 用量与成本脱敏记录 | `GET /summary-jobs/{job_id}` 与 `knowledge_summaries.usage_json` 准确记录输入/输出 Token 与耗时，无敏感凭证 | `PENDING / NOT RUN` | 待填写 |
| SA-08 | 提供商超时/限流/畸形输出降级 | 模拟短超时或受限配额时，任务按策略重试后可显式披露 `partial`/`failed` 或抽取式降级，不静默写脏摘要 | `PENDING / NOT RUN` | 待填写 |

---

## 4. 跨进程 RQ Worker 与故障恢复验收

| 编号 | 检查项 | 验收标准 | 状态 | 执行人 / 记录 |
|---|---|---|---|---|
| SA-09 | 独立队列路由验证 | `knowledge_summary` 与 `knowledge_projection` 任务准确路由至 `atp_background` 队列并被独立 Worker 消费 | `PENDING / NOT RUN` | 待填写 |
| SA-10 | Worker 强杀（`SIGKILL`）租约回收与恢复 | 摘要任务运行中强杀对应 RQ Worker，等待心跳/租约超时后，状态对账准确回收/标记失败，支持显式重试且不产生重复当前修订 | `PENDING / NOT RUN` | 待填写 |
| SA-11 | 用户取消任务（Cancel）传播 | 对 `queued` / `running` 摘要任务调用 `POST /summary-jobs/{job_id}/cancel`，Worker 停止发布结果，CAS 拦截滞后写回 | `PENDING / NOT RUN` | 待填写 |
| SA-12 | Redis 瞬断容错与状态对账 | 短暂抖动期间 `probe_claim` 返回 `UNKNOWN` 保留所有权不误杀任务，恢复后状态一致 | `PENDING / NOT RUN` | 待填写 |

---

## 5. 并发工作负载共存验收（Agent + Pipeline + Knowledge Center）

| 编号 | 检查项 | 验收标准 | 状态 | 执行人 / 记录 |
|---|---|---|---|---|
| SA-13 | 多队列隔离不饿死 | 在 `atp_background` 执行 20 篇批量摘要与投影回填期间，并发触发 SuperAgent（`atp_agent`）与本地测试流水线（`atp_pipeline`），三类任务均正常推进无长期阻塞 | `PENDING / NOT RUN` | 待填写 |
| SA-14 | 并发审核乐观锁校验 | 两名测试人员并发提交 `POST /summaries/{id}/review`（相同 `expected_review_revision`），仅首个成功，后者返回 `409 Conflict` | `PENDING / NOT RUN` | 待填写 |
| SA-15 | 阅读器读写与文档更新并发一致性 | 摘要生成期间更新文档新版本，旧任务发布前被 CAS 拦截，既有已生成摘要准确标为 `stale` | `PENDING / NOT RUN` | 待填写 |

---

## 6. 数据库备份、升级与恢复实测

| 编号 | 检查项 | 验收标准 | 状态 | 执行人 / 记录 |
|---|---|---|---|---|
| SA-16 | 升级前全量备份与清单校验 | `pg_dump -Fc` 与 `pg_restore -l` 执行通过，SHA-256 存档完整 | `PENDING / NOT RUN` | 待填写 |
| SA-17 | 存量四表数据与索引指纹一致性 | 按 `migration-and-rollback.md` 第 4 节核对，升级前后四张核心 RAG 表行数与指纹 100% 一致 | `PENDING / NOT RUN` | 待填写 |
| SA-18 | 备份恢复演练（克隆库） | 将升级前备份恢复至临时库并启动旧版应用健康检查通过，确认应急恢复路径可用 | `PENDING / NOT RUN` | 待填写 |
| SA-19 | 应用层快速回滚验证 | 关闭自动摘要开关并验证旧版镜像连接新 Schema 时基础 CRUD/检索正常，不触发任何自动删表 | `PENDING / NOT RUN` | 待填写 |

---

## 7. 权限边界与多租户隔离现场核查

| 编号 | 检查项 | 验收标准 | 状态 | 执行人 / 记录 |
|---|---|---|---|---|
| SA-20 | 角色分级权限（`viewer` / `tester` / `admin`） | `viewer` 可读概览/目录/原文/证据，但调用摘要预览/触发/取消/重试/审核均返回 `403` | `PENDING / NOT RUN` | 待填写 |
| SA-21 | 跨项目资源隔离 | 项目 A 成员访问项目 B 的文档、章节、摘要、证据解析与关联资产接口均返回 `403`/`404`，零信息泄漏 | `PENDING / NOT RUN` | 待填写 |
| SA-22 | 未授权业务资产与已软删文档隔离 | 未加入 `authorized_asset_types` 的资产不可见；已软删文档的原文、证据解析与摘要交接均被拒绝 | `PENDING / NOT RUN` | 待填写 |

---

## 8. 宿主机容量与性能实测基线

| 编号 | 检查项 | 验收标准 | 状态 | 执行人 / 记录 |
|---|---|---|---|---|
| SA-23 | 宿主机资源水位监控 | 批量回填与并发验收期间，宿主机 CPU、内存、磁盘 IOPS 及 PostgreSQL 活跃连接数未触及告警阈值 | `PENDING / NOT RUN` | 待填写 |
| SA-24 | 300+ 文档目录与阅读器延迟 | `/overview`、`/catalog`（分页 <= 100）、`/documents/{id}/sections`、`/content`（<= 64KB）、`/evidence/resolve` P95 延迟符合基线且响应体有界 | `PENDING / NOT RUN` | 待填写 |
| SA-25 | 浏览器端到端冒烟（真实反向代理/HTTPS） | 目标域名下 5 标签页切换、三栏阅读器跳转、高亮证据、SuperAgent 交接抽屉、深浅色主题均无控制台报错 | `PENDING / NOT RUN` | 待填写 |

---

## 9. 验收结论与签字栏

- **目标服务器验收结论**：`PENDING / NOT RUN`
- **发布负责人签字 / 日期**：`________________`
- **运维 / DBA 签字 / 日期**：`________________`
- **安全与 QA 签字 / 日期**：`________________`
