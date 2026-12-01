# AI-Test-Project V2 开源源码复用与合规报告

> 完整逐项台账参见仓库根目录 [docs/source-migration-matrix.md](file:///Users/a1/Desktop/ai-test-project/docs/source-migration-matrix.md) 及许可证声明 [THIRD_PARTY_NOTICES.md](file:///Users/a1/Desktop/ai-test-project/THIRD_PARTY_NOTICES.md)。

## 1. 源码复用四分类策略统计

所有 V2 核心能力均已明确归属以下四类之一，杜绝“阅读 README 后从零重写并宣称迁移”或盲目复制第三方代码：

| 分类 | 说明 | V2 代表落地项 |
| --- | --- | --- |
| `SOURCE_REUSE` | 合法复用 MIT 开源项目源码并按需安全加固 | TestJam（测试管理数据模型与状态流转）、GeniusQA（7 个数据工厂工具模块，已完成 XXE 加固）、FastAPI Full-Stack Template（工程骨架与认证模式） |
| `SDK_INTEGRATION` | 直接集成成熟专业 SDK/组件库 | Pydantic AI、Schemathesis、Faker、Playwright Python、MCP SDK、JiWER、Langfuse、Ant Design ProComponents、`openapi-typescript` |
| `SERVICE_INTEGRATION` | 外部专业引擎/服务标准协议适配 | Jenkins/Dagu/云效流水线、Git Smart HTTP、飞书匿名分享、OWASP ZAP/WireMock/FunASR/外部 LLM（适配器就绪，真实外部集群状态见已知问题） |
| `CUSTOM_REQUIRED` | 无合适成熟开源替代的平台胶水与特色规则 | 组织/项目多租户隔离、SSRF DNS+IP Pinning 传输层、Agent 工具权限与 `args_hash` 审批门禁、非重叠 10ms 网格 RTTM DER 计算、V1→V2 ETL 迁移脚本 |

## 2. 合法复用源码清单（固定 Commit 与安全改造）

| 来源仓库 | 固定 Commit | 许可证 | V2 落点 | 关键改造说明 |
| --- | --- | --- | --- | --- |
| `jamofer/testjam` | `c23f6767` | MIT | `backend/app/modules/test_management/` | 适配 V2 组织/项目多租户隔离、SQLAlchemy 2.x 同步会话与统一执行协议 |
| `GeniusQA/GeniusQA` | `4e036857` | MIT | `backend/app/modules/data_factory/tools/`（7 个工具文件） | 使用 `defusedxml` 替换原生 `xml.etree`/`minidom` 防 XXE；移除无关外部耦合 |
| `fastapi/full-stack-fastapi-template` | `f8c6c147` | MIT | `backend/app/core/`, `backend/app/modules/system/` | 升级密码哈希、登录锁定、Token 吊销表与审计日志 |

## 3. 明确禁止源码复用的项目（许可证红线）

以下项目在 P0 源码审计中已确认存在许可证冲突或技术栈不兼容，**仅作产品交互与需求参考，V2 代码库中零字节复制**：

- `ARTEX`：**AGPL-3.0**（强传染性网络开源许可）— 严禁复制源码。
- `testhub_platform`：**GPL-3.0**（强传染性许可）— 严禁复制源码。
- `thorotest`：**Commons Clause v1.0**（非商业限制条款）— 严禁复制源码。
- `MeterSphere`：**GPLv3 / 商业双许可且为 Java 栈** — 严禁复制源码。

## 4. 版权与合规检查结论

- 所有 `SOURCE_REUSE` 与核心 `SDK_INTEGRATION` 均已在 [THIRD_PARTY_NOTICES.md](file:///Users/a1/Desktop/ai-test-project/THIRD_PARTY_NOTICES.md) 登记许可证类型、原始仓库与版权归属。
- 已通过 `test_zero_langgraph_across_codebase_and_env` 验证：全库源码、依赖清单及运行环境中均不存在 `langgraph` 及相关残留。
